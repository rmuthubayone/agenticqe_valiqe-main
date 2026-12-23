Archived 2026-12-10: historical; superseded by `agent/intelligence/design/DESIGN.md` (the one current design document; its 4.x.y numbers are this plan's).

# BayOne VALIQE – Work Plan

Status: **Build in progress** (2026-10-08). Done: design (`design/DESIGN.md`), global shell, Automation Build, Execution and Administration (MVP + P1), crawl jobs, application portfolio, application map. See §9. Live status document: https://claude.ai/code/artifact/29f1db1b-7183-4e7b-8915-a0d585b452ee
Folder: `agent/intelligence/` (tracked in git).

Scope (framework-neutral): the platform works with Playwright TypeScript, JavaScript and Python, and Robot Framework (Browser library); API tests are pytest or Playwright Python. Rows below written when Robot Framework was the first target name `.robot` files, resources or Robot's own logs: they describe the Robot Framework case, and the other frameworks follow the same flow through their framework map (`agent/src/framework_maps/`).
Wireframe: `agent/intelligence/design/wireframe.html` (open in a browser).

---

## 1. Purpose

A single platform where a QE user can:

1. **Analyse requirements and business processes** – later; out of scope for the MVP.
2. **Discover the application** – crawler.
3. **Build automation scripts** – orchestrator.
4. **Execute automation scripts** – runner.
5. **View metrics and KPIs** – about the application under test *and* about the solution itself.
6. **Later modules:** test data, business process mining, change intelligence / impact analysis.

## 2. Scope decisions (agreed)

| # | Decision |
|---|---|
| 2.1 | **Application-agnostic.** Nothing application-specific in code; each application is described only by JSON config (AGENTS.md rule). |
| 2.2 | **SAP is out of scope** (SAP connector, SAP event logs, ABAP, SAP GUI). Business process mining stays in the product as an **application-agnostic** module: it mines flows, variants and deviations from crawler journeys and test runs, and later from usage logs. |
| 2.3 | **Removed for now:** Data Intelligence; connectivity to several test-management tools (Xray, TestRail, qTest, ALM). |
| 2.4 | **Low priority (P2):** Jira and Zephyr connectors. |
| 2.5 | **Requirements analysis is part of Business Process Intelligence.** Out of scope for the MVP; added later. |
| 2.6 | **Data is built over time** from the platform's own outputs. |
| 2.7 | **Model: local Qwen2.5 via Ollama** (`qwen2.5-coder:3b`, CPU). Code does the analysis; the model only labels and phrases, with output constrained to a JSON schema and a code fallback. |
| 2.8 | **Claude builds it**, milestone by milestone, with `unittest` tests and real acceptance output pasted after each milestone. |
| 2.9 | **Crawl, Orchestrate and Run are three separate actions.** |
| 2.10 | **Collect every outcome** (see §5). Solution KPIs are defined by the owner later; the data must already be there when they are. |

## 3. Changes to the reference design (agreed)

| # | Change |
|---|---|
| 3.1 | Rename SAP-flavoured terms: "Active Landscape" → **Active Application**; "Process instances" → **Runs / journeys**. |
| 3.2 | Use **top flows + state graph** instead of a fixed 5-step chain. |
| 3.3 | **Crawl / Orchestrate / Run tests** instead of "Run discovery". |
| 3.4 | **Data freshness** on every card; an empty state names the action that fills it. |
| 3.5 | Custom Code Intelligence, Production Telemetry and Data Intelligence are not in the navigation. |
| 3.6 | Health categories are **passing / flaky / failing / untested**. |
| 3.7 | Navigation follows the QE lifecycle: **key sections, with sub-features listed under each** (§4). |

## 4. Product structure: sections and sub-features

**Priority:** MVP is the first release; P1 is the next; P2 is later; "Later" means out of MVP scope and planned afterwards; "Not set" waits for the owner.
**Effort:** Simple is 1–2 weeks, Medium is 3–5 weeks, Complex is 6+ weeks (relative sizing).
The IDs in brackets are the component numbers from the first draft, kept so earlier decisions remain traceable.

### 4.0 Global shell (on every screen) — MVP
| # | Sub-feature | Priority | Effort | Notes |
|---|---|---|---|---|
| 4.0.1 | Sidebar navigation with sections and sub-features (A1) | MVP | Simple | Items not yet built show their priority badge |
| 4.0.2 | Active application card (A2) | MVP | Simple | App, last crawl, last run, data loaded |
| 4.0.3 | Environment switcher (A3) | MVP | Simple | |
| 4.0.4 | Breadcrumb and page header (A4) | MVP | Simple | |
| 4.0.5 | Action buttons: **Crawl**, **Orchestrate**, **Run tests** (A5) | MVP | Medium | Background job runner: start, status, log tail, cancel; localhost only |
| 4.0.6 | Export report: HTML, and PDF through Playwright (A6) | MVP | Simple | |
| 4.0.7 | Light/dark theme, help (A7) | MVP | Simple | |
| 4.0.8 | **Job tray**: running and finished jobs, opened from the header | MVP | Simple | Shared by 4.0.5 |

### 4.1 Command Center
| # | Sub-feature | Priority | Effort |
|---|---|---|---|
| 4.1.1 | Application portfolio (B1) | P1 | Simple |
| 4.1.2 | Cross-app alerts (B2): built 2026-10-09 (`qeip/command_center.py`): the feed's warnings and errors of every application plus each crawl's error findings, last `alerts.days` (7) days; by application, category (tests broke, runs / builds failed, KPIs dropped, crawl errors, platform), severity; acknowledge / restore (audited) | P2 (set by the owner 2026-10-08) | Simple |
| 4.1.3 | Recent agent activity (B3): built 2026-10-09: every job of every kind and application with who started it; totals per kind (done, failed, average time) and per application; running now (refreshes while a job runs); period, kind, application, status filters | P1 | Simple |

### 4.2 Business Process Intelligence — Later
| # | Sub-feature | Priority | Effort | Notes |
|---|---|---|---|---|
| 4.2.1 | Requirements intake (stories, Excel, documents) | Later | Medium | |
| 4.2.2 | Requirements analysis: testable conditions, ambiguity and gap flags | Later | Complex | Qwen, constrained |
| 4.2.3 | Process mining: flows, variants and deviations from journeys and runs (C2, C7) | Later | Medium | Application-agnostic |
| 4.2.4 | Scenarios & coverage: requirements ↔ flows ↔ tests (E1) | Later | Medium | |
| 4.2.5 | Test generation inbox: draft tests for approval (E2) | Later | Complex | Reader → constructor → checker |

### 4.3 Application Discovery
| # | Sub-feature | Priority | Effort | Notes |
|---|---|---|---|---|
| 4.3.1 | Crawl jobs: history, configuration used, outcome | MVP | Simple | MVP view of 4.0.5 |
| 4.3.2 | Application map: pages and states with screenshots (D1) | P1 | Simple | |
| 4.3.3 | Flow explorer: interactive state graph (C6) | Later (set by the owner 2026-10-08) | Medium–Complex | |
| 4.3.4 | Element catalog: per crawled page, every element (all states) with its best selector, stability (fragile / unique selectors), shown when, and the tests that use it; plus every locator the tests use with its page-type check and run history | P1 | Medium | Built 2026-10-08; shares qeip/elements.py with 4.4.4 |
| 4.3.5 | Crawl health findings: console errors, HTTP errors, broken links, slow pages (S7) | P2 (set by the owner 2026-10-08) | Simple | Built 2026-10-09 (`qeip/crawl_health.py`, `qeip/health_check.py`): from the crawl (4xx pages with the crawled pages linking to them, 5xx, empty, frozen, not reached) and from a **health check** job (lane "health") that opens crawled pages in headless Chromium and records console / page errors, 4xx / 5xx requests, failed requests and load time; the same problem on many pages is one finding; third-party = warning. The crawler itself records none of the check's signals (crawler.py untouched). Verified on one shop application: broken links from the crawl, and a sample check that found an HTTP error, a script error and slow pages |
| 4.3.6 | Crawl configuration, read-only (C9) | P1 | Simple | Built 2026-10-09 (`qeip/crawl_config_view.py`): every setting of the active application and environment with its value and source (config, environment, defaults.json, joined, crawler default) and the config's own `//` notes; identities, journeys and recordings, pages, pre-actions summarised; secrets masked; changed-since-last-crawl warning; saves from the audit log; link to edit in Administration |
| 4.3.7 | Integrated recorder: a Record button opens a Chromium window (Playwright, persistent profile per application) on the chosen application and environment, with the recorder's action capture injected (only the needed code copied: `agent/src/record_page/`, no extension). The recording (`*.recording.json`, recorder format) is saved into the application's recordings folder, where `recording_reader.py` reads it as a crawler journey (the flows to drive with data); every page opened gets a default page scan into the scan inbox (4.3.8) | P1 (set by the owner 2026-10-08) | Complex | Built 2026-10-09 (`agent/src/page_recorder.py`, `qeip/recordings.py`, Discovery › Recorder). Owner 2026-10-09: bring only the necessary recorder code, not the extension as is. No automatic sign-in. Not recorded (left out of the copy): validations, step markers, screenshots, API calls, data parameters; back / forward / reload are recorded as goto. `AGENTS.md` still forbids using `..
ecorder` and must be updated by its owner |
| 4.3.8 | Scan and save one page: Scan a URL (new page) or Rescan a page of the application map; the scan is compared with the crawl (known / new page, same state, kinds of controls added / removed, elements added / removed / changed, tests on its route, a scan that ended on another address) and saved (its earlier results to history) or discarded; then Re-crawl from the page, this page only or 1–3 levels of links. Old results are kept as history (last 5): shown for failure analysis only (4.5.3), never used for locators | P1 (set by the owner 2026-10-08) | Medium (scan) + Complex (partial re-crawl merged into the existing crawl) | Built 2026-10-09: crawler `--url` mode (`crawl_url`, `adopt_scan`, `archive_page`), `qeip/page_scans.py`, Discovery › Scan one page, history and Rescan / Re-crawl on the map's page. Tests through a saved / re-crawled page are flagged "needs rebuild" until a build of theirs succeeds. Drift check job: not built yet (§8.5) |
| 4.3.9 | Variants within one page type: promotions, grouped / bundle offers, recommendations (core + optional sections, variety-based full crawls, data requirements for optional sections) | Last (2026-10-08) | Complex | Design in §8.6 |
| 4.3.10 | SAP object spy: the SAP GUI sessions open on this machine as an object tree (connections, sessions, windows, elements, loaded as expanded); every property of an element (read from its COM type information), its data (table control, ALV grid, tree, combo box entries), the session's info; the SapGuiLibrary keyword lines that act on it, primary locator first: the tooltip (Tooltip, else DefaultTooltip) when the library's tooltip search finds this element first (with a parent argument in a popup), else the Id; a tab: Click Tab By Name first (with the tabstrip's instance, counted as find_object_by_type does, and wnd[N]/usr in a popup); a capture is recorded at once with the tooltip assumed, the check runs after on a thread of its own against a per-screen tooltip index (walked once per screen, kept current while the mouse is over SAP GUI) and updates the step (Ids relative to the session, tooltips with ${SPACE}, backslashes escaped); tab contents are picked (SAP gives a tab only its header's size); find in a window, export a window's element tree as JSON; Highlight (SAP GUI's red frame); Spy: hover an element in SAP GUI, a click (not passed to SAP GUI) or a tap of Ctrl opens it in the tree. Record: the user works in SAP GUI and each action becomes a step (SAP GUI's recording events: GuiSession.Record and Change, through an event sink made by hand since makepy cannot read SAP GUI's type library; typed values, Run Transaction for the command field, Send Vkey, clicks, tabs, checkboxes, combo boxes, grid / tree actions, a comment for anything else; passwords never recorded; a click on a read-only element, which SAP GUI does not record, or a tap of Ctrl on any element is a read step: Sap Get Value into a variable named after its tooltip, Get Statusbar Message, Get Window Title, and Element Value Should Be with the value shown; a focus on a label is a step only with the F2 / double click that follows: Sap Click Element; Validate (page and mini toolbar: Value equals / Value contains / Exists / Read into variable): the next click on SAP GUI, kept from it, is a validation of the element under the red frame, Esc cancels; each recorded step's element is framed in red) in a recorded script (a box per step: its statement chosen among the element's lines, copy, reorder, remove; copy the script or a test case) until Stop; Pause (clicks reach SAP GUI, nothing captured); a mini toolbar over SAP GUI, opened by Spy (Document Picture-in-Picture, Chrome / Edge) with Spy, Record, Pause / Resume, Stop, Validate, Copy script and the last 3 steps' statements; physical pixels, so display scaling does not shift it | P1 (asked by the owner 2026-10-10) | Medium | Built 2026-10-10 (`qeip/sap_spy.py`, `ui/js/views/sapspy.js`, Discovery › SAP object spy). Needs SAP GUI scripting enabled; reads only. The spy stops by itself when no page has polled it for 30 s (tab closed). Recording to test built 2026-10-16 (`qeip/sap_recordings.py`): recordings saved; Build test… turns one into a suite and a data file of the SAP framework (its resources' keywords matched on their SAP GUI actions, Send Vkey = a button's (Enter) / (Fn) tooltip; values to Get Data columns, checks to Expected columns, reads to Set Data, passwords to Get Secret), previewed, written without overwriting unless forced, dry-run. Not built: the table / data-row loop (one row per iteration and delimited values in a field cover items) |

### 4.4 Automation Build
| # | Sub-feature | Priority | Effort | Notes |
|---|---|---|---|---|
| 4.4.1 | Build jobs: orchestrator stage progress per test | MVP | Simple | MVP view of 4.0.5. 2026-10-26 (qeip/build_review.py): a build is judged by its run (passed / run failed at step N / partial / not run / failed at stage X and why, from the summary or the log) in the history, the build page, Recent activity; risks the build's own warnings predict (no element fits on any scan, steps not crawled, hand edit kept over a change) kept in the summary and shown on the build and on the build / run forms before starting (confirm); local model, Claude and supervisor fixes per build; a test's build timeline (#/build/builds/timeline/<test>); a build without a typed folder uses the app's latest crawl; publish no longer warns about old tests never published here. Also 2026-10-26: the history filtered (test, verdict, status, dates, words) and paged, the filter kept; Build trend (#/build/builds/trend: verdicts, passed after build, median time by stage, plan reused and why, model calls per day or week); Build again (same tests, options and run; start-at choosable) and the form's quick picks (last run failed, not built, flagged by a page change); the plan's code input is only the locator code it uses, and a plan or locate that runs again says why (orchestrator). Then: a live stage strip on the build page (done / reused / running / waiting, time left from the median stage times); Compare with the previous build (#/build/builds/compare/<job>/<test>: numbers, risks, supervisor findings, steps; NEW-79, 2026-11-29: the per-build code snapshots, their code diff and the hand-edits card were removed, nothing wrote their source any more; the Your edits and the build card stays); the start form's test search, crawl picker, what Start at / End at skip and the supervisor's mode |
| 4.4.2 | Automation assets: page and keyword files of the framework (Robot: `.robot` and resources), keyword reuse (E3) | P1 | Simple | Review 2026-10-26: reads where builds publish (`pipeline_files.published_dirs`: the framework of agent/framework.json, else agent/output) - so do Test data and locator fixes; suites with their test case, last run and pages; pages with their tests and locators (link to Locator health of that page); hand edits from the publisher's state (edited since the build, kept / conflict / lost, edited copies set aside, shown against the file); keyword reuse from Keyword usage (Robot parser, through other keywords); the old agent/output publish moved to data/deleted/output |
| 4.4.3 | Test data: inputs, generated values, secrets redacted (E4) | P1 | Simple | Full test-data management later |
| 4.4.4 | Locator health and self-healing: failing (a run failure naming the locator), ambiguous on its page type, not located, data template fitting nothing, fragile; proposals = the same element's other recorded selectors, each counted on every crawled page of its type; a person approves; written into the published page resource and put back after rebuilds; revert | P1 (set by the owner 2026-10-08) | Medium | Built 2026-10-08; shares qeip/elements.py with 4.3.4. The framework copy (Apps/<app>) is not changed |
| 4.4.5 | Duplicate / redundant tests (S10): exact duplicates, same flow with different data (merge into one data-driven test), near duplicates (the workbook reader's 90% word rule), shared steps (the same first 3 steps or 3+ identical steps); side-by-side view | P1 (set by the owner 2026-10-08) | Simple | Built 2026-10-08 on the owner's request |
| 4.4.6 | Test case editor and upload: create / edit in the UI (objective, pre-conditions, steps with their actions shown live, expected results, JSON view), save and build, versions (last 20) with restore; upload CSV / Excel (one row per step or one row per test), review and fix before import; Excel / CSV template | P1 (requested 2026-10-08) | Medium | Built 2026-10-08. New test case format: steps are plain sentences, the action is the action word each step uses (`agent/src/test_case_format.py`); older format still read. Review 2026-10-26: list shows last run, built time and what needs fixing (no action, a secret in a step), orchestrator listing errors; select tests to Build / Run / Export (Excel, CSV); editor asks before leaving unsaved changes, warns on secrets, Copy / Rename (versions and test data edits follow), version changes vs the editor, step suggestions (action words, then the latest crawl's controls and pages; `qeip/step_words.py`, cached in `data/step_words/`) |
| 4.4.7 | Test data editor: edit the values a built test runs with (`output/data/<test>.json`), reset to the built value; secrets replaceable, never shown | P1 (requested 2026-10-08) | Medium | Built 2026-10-08. Used by the next run without a rebuild; edits kept in `data/test_data/` and put back after every build. 2026-10-26: the framework's data sheets (`Test Data/<test>.json` {"Data": [rows]} / `.xlsx`): rows edited in the file the run reads (TEST_DATA_FORMAT), added / copied / deleted, a cell reset to the build's value (`.generated`), columns the suite writes (Set Data) read-only, stale edits refused (409); JSON / Excel compared and copied either way; Common Test Data tab; list with rows, edited cells, plain-text secrets, copies differing, last run; one secret rule (schema.SECRET_KEY) for masking and step warnings, decisions quoting a secret masked |
| 4.4.8 | Build job "End at" stage: any stage, default **run** (execution); run mode, browser and timeout shown when it ends at run | P1 (requested 2026-10-08) | Simple | Built 2026-10-08. End at = run queues a run job after each build job, started only when that build succeeds (after its hooks put edited test data back); earlier stages use orchestrator `--stop-after`. Scheduled builds follow the same default |
| 4.4.9 | Column mapping for test case upload: when a CSV / Excel file's columns differ from ours, the user maps each column (Test Case Name, Objective, Pre-Condition, Step, Test Data, Expected Result, or ignore) in the upload review; mappings saved per file layout and reused | P2 (requested 2026-10-08) | Simple | Built 2026-10-08: Columns panel per sheet in the upload review; mapping remembered per column layout (data/upload_mappings.json); sheets the reader did not recognise list their columns to map |

### 4.5 Execution
| # | Sub-feature | Priority | Effort | Notes |
|---|---|---|---|---|
| 4.5.1 | Run jobs: queue and history | MVP | Simple | MVP view of 4.0.5 |
| 4.5.2 | Run results: per-step PASS / FAIL / WARN / NOT RUN / NOT BUILT (E5) | P1 | Medium | |
| 4.5.3 | Failure triage (E6) | P1 | Medium | Later addition: compare the failed step's page with its history (4.3.8) to show what changed. Triage agent built 2026-10-16 (`qeip/triage_agent.py`, `qeip/triage_packs/sap_gui.json`, `robot_results.failure_detail`): framework results (platform suite runs and output.xml files in the frameworks' folders) read down to the failed keyword (chain, args as written, message, log, screenshots); rule packs (SAP GUI) and a keyword condition in the rules; failures grouped by cause; the local model (triage.* settings) explains the groups no rule does, its answer schema-constrained and code-checked, kept per cause, logged in model_calls; CLI for runs outside the platform |
| 4.5.4 | Environment readiness (E7) | P1 | Simple | |
| 4.5.5 | Flakiness and quarantine (S2) | P2 (set by the owner 2026-10-08) | Simple | Built 2026-10-09 (`qeip/flakiness.py`, Execution › Flakiness & quarantine): per test its latest `flaky.window` live runs since its last successful build; flips, flakiness % (changes / (runs − 1)), state flaky / failing / stable / too few; each failure's first failed step, page and triage cause, and whether every failure stops at the same step (a real problem) or not; quarantine with a reason (audited): left out of a run of all tests unless the run form includes it, not blocking release readiness; quarantine / release suggestions |
| 4.5.6 | Change-based test selection (S8) | Later (set by the owner 2026-10-08) | Medium | |
| 4.5.7 | Results after execution: a finished run job links each test to its result; the result page opens Robot's detailed log and report (served from the results folder, so their screenshots show) and shows the failure screenshots as thumbnails linking to the full image | P1 (requested 2026-10-08) | Simple | Built 2026-10-08 |
| 4.5.8 | Framework runs (requested 2026-10-09): run the suites of any supported framework in the workspace; results into the ledger | P1 | Medium | Built 2026-10-09 (`qeip/frameworks.py`, `qeip/robot_results.py`, `qeip/robot_quarantine.py`, Execution › Framework runs): pick suites / folders, argument file, tags, test names, variables, live or dry; `python -m robot` in the framework's folder with its own .venv when it has one; results in `data/suite_runs/<time>/` (nothing written into the framework), Robot log and report served sandboxed; every test of output.xml into the job summary and step_outcomes (`<framework>:<suite file>::<test>`), so flakiness, telemetry and reports cover framework tests and scenario runs too; quarantined tests left out by a pre-run modifier. Verified: a public demo shop Cart suite, live, headless, 2 PASS |

### 4.6 Insights

Hidden from the sidebar 2026-11-03 (owner), with Execution › Framework runs (4.5.8) and Flakiness & quarantine (4.5.5): the screens are kept and still open from links (`hidden` in `ui/js/nav.js`).

| # | Sub-feature | Priority | Effort | Notes |
|---|---|---|---|---|
| 4.6.1 | Application KPIs: KPI cards, top flows, health donut, coverage (C1, C3, C4, C8) | P1 (C1); others Not set | Medium | Built 2026-10-09 (`qeip/insights.py`, Insights › Application KPIs): states (current crawl), flows (journeys of the config and recordings, coverage = their crawled pages on a built test's route), last-run pass rate (PASS / executed steps of each test's latest run), automation coverage (states on a built test's route, per page type), test health passing / flaky / failing / untested (flaky = a pass and a failure among its last 5 runs since its last build, from the ledger); deltas and trend from KPI snapshots (`data/kpi_history.json`); every number opens its rows |
| 4.6.2 | Intelligence feed (C5) | P1 | Simple | Built 2026-10-09: the ledger's events in plain words plus derived items (a test that broke / passes again, a crawl with more or fewer states than the one before, a KPI that moved, tests to rebuild after a page changed); filters (application, severity, kind), older events; also on the KPI summary |
| 4.6.3 | **Solution KPIs**: the platform's own performance; metrics defined later by the owner | Later (data collected from MVP) | Medium | SOL-B (2026-11-28): folded into Build > Build trend (one rule for built and passed: Build review's pairing; steps found, model use per stage and backend and time per build, per day or week, project-scoped); the first-run-pass rule and the screen are gone, old address goes to the Build trend. History: first version built 2026-10-09 with a PROPOSED set the owner can change (`qeip/solution_kpis.py`, Insights › Solution KPIs): build success (tests built without an error), steps located (located / steps that need an element), first-run pass (the first run after each build of a test passed), model failed calls (per agent and model, with seconds), build time per test; period 7 / 30 / 90 days or all, all applications or one; weekly trend; rows behind every number. All from the ledger |
| 4.6.4 | Change and impact analysis: read pull requests / commits and the application's code base, find the impacted areas, then the impacted test cases | Last (re-prioritised 2026-10-08) | Complex | A project of its own; not page-scan based |
| 4.6.5 | Execution telemetry: trends (D4) | Not set | Simple | Built 2026-10-09 (`qeip/telemetry.py`, Insights › Execution telemetry): per day test and step pass rate, test runs passed / failed, average test time (SVG charts, `ui/js/charts.js`); per test pass rate, average and last time (slower / faster than before), result strip; failed steps per cause, page, page type and flow; steps that fail most; application, period and live / dry filters |
| 4.6.6 | Reports (E8, S9) | Not set | Simple–Medium | Built 2026-10-09 (Insights › Reports; module `qeip/reports.py` since 28 Nov): a self-contained HTML report (open / download) with the live execution of the last days, failure causes and test stability, written on demand or by a schedule of kind "report". The release verdict (GO / NO-GO, its criteria, settings and history) that came with it was removed on 28 Nov: VALIQE keeps no release-based executions |

### 4.7 Administration
| # | Sub-feature | Priority | Effort | Notes |
|---|---|---|---|---|
| 4.7.1 | Applications & environments: onboarding, config editor, identities (F1) | P1 | Medium | Secrets only as `${secret:...}` references |
| 4.7.2 | Agent configuration: enabled agents, model and parameters per agent, limits, schedules, deny lists (F5) | P1 | Medium | |
| 4.7.3 | Models: Ollama status, model, latency, fallback (F2) | P1 | Simple | |
| 4.7.4 | Audit log: every agent run with inputs, outputs, evidence (F3) | P1 | Simple | Reads the outcome ledger |
| 4.7.5 | Platform settings: paths, retention, schedules (F4) | P1 | Simple | Retention extended 2026-10-09 (`qeip/housekeeping.py`): job logs, decided page scans (30 days; a scan waiting for a decision is never deleted, a lost one becomes failed), recording sessions (14), exports (30), config backups (90; the newest of each file kept); at start-up and once a day; Settings › Storage shows the sizes and has Clean up now |
| 4.7.6 | Connectors: Jira, Zephyr, connector SDK (H1–H3) | P2 | Medium | |
| 4.7.7 | Frameworks (requested 2026-10-09): the platform points at a workspace folder that can hold several frameworks of any supported kind | P1 | Medium | Built 2026-10-09 (`qeip/frameworks.py`, Administration › Frameworks): setting `frameworks.workspace` (default the repository) searched `frameworks.scan_depth` levels for frameworks (Robot files plus Resources/ or Tests/, run/*.args, robot.toml or a pyproject naming robot); folders added by hand; hide / remove; the active one (`frameworks.active`) is what the keyword catalog and the scenario builder read and write; scenarios remember their framework |
| 4.7.8 | Sign-in and roles (requested 2026-10-09) | P1 | Medium | Built 2026-10-09 (`qeip/auth.py`, Administration › Users): off until the first administrator is created; then every API call needs a session (HttpOnly cookie, `auth.session_hours`); roles viewer / editor / admin; passwords as salted PBKDF2 hashes; 10 wrong passwords lock a name for 5 minutes; the signed-in name is the actor of every audit row and job |
| 4.7.9 | Enterprise access: projects, roles per project, permissions (requested 2026-11-09) | P1 | Large | Built 2026-11-09 in 5 stages. Sign-in with platform administrators and one role per project (ready-made Project admin, Test engineer, Executor, Viewer; custom roles on Administration › Roles); a permission per functionality and a rule for every API route (`qeip/permissions.py`, default deny); persisted sessions, idle sign-out, temporary passwords, disable, password policy. Projects (`qeip/projects.py`, Administration › Projects) own their applications, frameworks and main framework, scenario folder, members and their own settings; the request's project scopes every list and refuses another project's application, test, job or framework. Scenario Builder per project (steps from the project's frameworks only, audited before/after, runs name who started them). Menus and buttons follow the person's permissions; Project settings for project administrators; audit filters by project and person; Help › Access guide. Later: company sign-in (OIDC), approvals, per-environment limits |
| 4.7.10 | Notifications: execution results to Microsoft Teams, Slack and Zoom (requested 2026-11-09) | P1 | Medium | Built 2026-11-09. The `notify` package, a repository of its own (installed with `pip install -e <the notify repository>`, standard library only, usable by any framework: command line, Robot listener, code) turns a run (Robot output.xml, or what the caller knows) into a Teams Adaptive Card, a Slack Block Kit message or a Zoom full-format message; each channel sends every run, failures only, or failures and the first pass after one, for the result kinds it takes. The portal sends scenario, framework, test and Script builder runs to each project's channels (Project settings › Notifications), else the platform's default ones (Administration › Notifications); the standalone builder sends its scenario runs to the folder's channels (Notifications). Webhook URLs and Zoom tokens kept out of git and never shown again; changes audited; last messages listed; without the package installed the screens say how to install it. Later: Microsoft Graph / Slack app tokens as other ways in |

### 4.8 Suggested additions still unplaced
S3 evidence drill-down, S4 single approval inbox, S5 accessibility scan (new dependency), S6 visual change detection, S11 model quality monitor, S12 CI trigger. Priority not set.

### 4.9 Automation Scenario Builder
Requested 2026-10-09 (first as "E2E scenario builder", 4.4.10). The framework's application keywords / page methods are stitched into one end-to-end scenario, with suggestions for missed steps; the scenario's test data is filled on screen or through a downloaded template.

| # | Sub-feature | Priority | Effort | Notes |
|---|---|---|---|---|
| 4.9.1 | Keyword catalog | P1 | Medium | Built 2026-10-09 (`qeip/keyword_catalog.py`, Automation Scenario Builder › Keyword catalog): the user keywords of `Resources/` and `Apps/<app>/` (.resource) and of the suites in `Tests/` and `Apps/<app>/Tests` (.robot: keywords defined in a suite and every call the tests make), generated or hand-written alike, read with Robot Framework's parser; listed by file name, grouped by application and type (shared, application, flow, page, test suite); filters (application, type, used in tests, with arguments) then search; per keyword its arguments and defaults, returns, documentation, the keywords it calls, the locator-file elements it uses, the keywords that call it and the tests that call it with the values they pass - a data column (Get Data) or an earlier step's result. Calls resolved through each file's Resource imports, so two applications' keywords of the same name stay apart. Folders are settings |
| 4.9.2 | Scenario editor: pick keywords from the catalog, order, remove; steps from several applications in one scenario | P1 | Medium | Built 2026-10-09 (`qeip/scenarios.py`, `ui/js/views/scenarios.js`, Automation Scenario Builder › Scenario editor): scenarios in `data/scenarios/<id>.json` (new, rename, copy, delete with a copy in backups, audited); two editors over the same file (decision 3): List (keyword picker with application, type and search filters; + or drag adds after the selected step; up, down, repeat, remove; drag to reorder) and Guided (choose applications, drag or click action cards grouped by page and flow with plain names and what each needs, a numbered scenario that stays in view); steps in words with no keyword yet (built by 4.9.3); each step shows its application, what it needs and gives; unsaved changes kept in the browser and offered back; save refuses a scenario changed elsewhere (409). A keyword whose file moved is found again by its call; one that is gone is reported |
| 4.9.3 | Plain-sentence steps: a step with no keyword yet is written as a sentence; the pipeline builds that one step | P1 | Complex | Built 2026-10-09 (`qeip/scenario_build.py`, Steps › Build steps in words): a step in words has an application; per application, a test case (`<scenario.test_case_dir>/_build/<test>/test_case.json`: Open the application, the application's steps up to its last step in words, keyword steps as sentences with their values) and a build job (orchestrator `--test-case`, the app's crawl as `--scans-dir`, `--framework <app>`, `--run none`); when it ends, the keywords under each step-in-words marker (`# Step N`) of the published `Apps/<app>/Tests/generated/<test>.robot` become that step's keywords (kept while its text and application stay the same). Needs an application with a crawl config and a crawl; the other steps are built only as context |
| 4.9.4 | Test data: one row per scenario; filled on screen or through a template | P1 | Medium | Built 2026-10-09 (`qeip/scenario_data.py`, Test data tab): fields from the keywords' arguments, named after the data columns the framework's tests read (Get Data), else after the argument; examples from those suites' workbooks; an argument bound to an earlier step's result (same name, or the framework tests pass that keyword's result) is shown apart, greyed, never edited; a fixed value on a step (an application, a role) is not data; Environment / Identifier default from the common workbook; template xlsx (with a "From earlier steps" sheet), csv or json by setting, all three read back, unknown and from-step columns reported |
| 4.9.5 | Output: a new test file of the framework (Robot: a `.robot` file) and `test_case.<extension>`, the extension from the setting; dry run; Run | P1 | Medium | Built 2026-10-09 (`qeip/scenario_output.py`, Output & run tab): `Tests/Scenarios/<Name>.robot` (each application's resource and the keywords' files imported; setup / teardown learned per application and per shared area from the framework suites that use the keywords; Get Data / Get Secret per field; calls with fixed values, data variables and earlier results; a step in words not built yet fails), `Test Data/<Name>.xlsx` (the framework's data rule), `<scenario.test_case_dir>/<Name>/test_case.<ext>`; files edited by hand are never overwritten without confirmation; dry run and live run as "scenario" jobs (own lane), results read from output.xml into the scenario's runs. Verified on a public demo shop: dry run PASS; live run PASS with `--variable BROWSER_CHANNEL:chromium` (this machine's headless shell does not start) |
| 4.9.6 | Missed-step suggestions, first checks: page continuity on the crawl map, data gaps, sign-in and checks after a page change | P1 | Medium | Built 2026-10-09 (`qeip/scenario_checks.py`, Suggestions tab): session start learned from the framework suites of each application (Test Setup or test body; with its application and role as fixed values), data gaps and unbuilt steps in words, page continuity on the crawl's page-type graph (route and the control to use), a page's check keyword after a page change; each with evidence, Add the step / Dismiss. The crawl graph is read once (minutes for a large crawl) in the background and kept in `data/crawl_graphs/` until the crawl changes |
| 4.9.7 | Missed-step suggestions, later checks: hidden elements (the crawl's reveal actions), sequences learned from tests and recordings | P2 | Medium | Built 2026-10-09: an element added to its page by another action in the crawl (and not acted on from the page's first state) suggests that action's keyword; a keyword that comes right before / after another in every framework test (at least 2) suggests it. Recordings are not used (browser events, not keywords); suites written by the builder are never evidence |
| 4.9.8 | Duplicate scenario checker (requested 2026-10-09) | P1 | Simple | Built 2026-10-09 (in the editor, live while editing, and Automation Scenario Builder › Duplicate scenario checker for all scenarios): a scenario's steps compared in order with every other scenario and every test of the framework (its user keyword calls): same steps, holds all the other's steps (or is inside it) without a gap, or similar (difflib ratio at least the setting `scenario.duplicate_threshold`, default 0.8); steps in words compared by their words; the scenario list shows each scenario's closest match; a scenario's own written suite and the suites of other scenarios are compared as those scenarios |
| 4.9.9 | Keyword usage identifier (requested 2026-10-09): which keywords are used by which test cases | P1 | Simple | Built 2026-10-09 (`qeip/keyword_usage.py`, Automation Scenario Builder › Keyword usage): by keyword (test cases using it directly, or through other keywords, and through suite / test setups and teardowns) and by test case (its keywords as a tree with "through X"); filters, search, scenarios included or not, CSV download. 2026-11-03 (owner): one screen with the catalog, Automation Scenario Builder › Keywords, tabs Catalog and Usage |
| 4.9.10 | Scenarios across frameworks (merged 2026-11-02 from the E2E-Framework project's scenario builder) | P1 | Complex | Built 2026-11-02 (`e2e/` package: catalog, planner, refs, datasheet, runner, workbook, `e2e/robot/` listener and execution report; `qeip/e2e_bridge.py`, API `/api/e2e/*`; `ui/js/views/e2e.js`, Automation Scenario Builder › Scenario editor): a scenario's steps are tests or keywords of several Robot frameworks (the scenario project's `frameworks.json`, each run with its own Python, settings and common data); a test's lines can be left out or taken out as a keyword step; keywords grouped with the step above run in one test (one login); Data flow per step (what it takes and gives, `{{step.Column}}` references, connections, a value for every step, remembered matches); test data with many rows (one run per row), Excel / JSON download and upload; runs step by step in each framework (portal jobs, kind `e2e`, lane `scenario`), stop on failure, one log and report, the execution report (HTML / PDF) with screenshots; Duplicate scenario checker over the project's scenarios. The project folder is the setting `scenario.project` (empty: found in the frameworks workspace). The earlier one-framework editor stays as Scenario editor (one framework) for steps in words, missed-step suggestions and the single `.robot` output, until those come to the new editor |
| 4.9.11 | Same fields and Scenario runs screens | P1 | Simple | Built 2026-11-02 (`ui/js/views/e2e.js`): names that are one field across frameworks (`fields.json`), the project's runs with their logs, reports and execution reports (`/api/e2e/results/...`) |
| 4.9.12 | Run progress, copied data links, source picker (requested 2026-11-04) | P1 | Medium | Built 2026-11-04: a run shows its steps as chips (per data row), done / running / waiting with times, where Robot is (test n of N, line n of N and its keyword: `progress.json` of the listener) and about how long is left (each step's median time in the scenario's earlier runs; `e2e.runner.run_progress`), on the Run tab and the run's job page; Data flow copies the links and values of another scenario whose steps are the same, in order (longest common run; `{{its step.Field}}` made this scenario's step ids; values set here kept unless replace); where a value comes from: Value, or framework > its test case above > the field (no Previous step choice). One code: E2E-Framework's launchers use `agent/intelligence/e2e` (its page `e2e/page` loads `ui/js/views/e2e.js`) |
| 4.9.13 | Scenario builder and Script builder kept apart (owner, 2026-11-04) | P1 | Medium | Built 2026-11-04: the **Scenario builder** (`ui/js/views/e2e.js`, across frameworks) uses whole tests only - no keyword list, no lines taken out as keyword steps (a keyword step of an older scenario still shows and runs; the engine keeps them); the **Script builder** (`ui/js/views/scenarios.js`, the former one-framework editor) builds a test from one framework's keywords and writes it into that framework as a .robot file. Each script keeps its framework, chosen when it is made (`framework`); its keyword catalog, data rule and output come from that framework (`Platform.script_tools`, `/api/keywords?framework=`), the active framework is not changed; scripts are compared with the scripts and tests of their own framework; steps in words are built in the active framework only |

#### Decisions (owner, 2026-10-09)
| # | Question | Decision |
|---|---|---|
| 1 | Building blocks | The keywords of the resources and the keywords in tests, whether generated or hand-written (4.9.1 reads both) |
| 2 | Generated keywords renamed by a rebuild | Scenarios are not rebuilt continually. A scenario refers to its keywords by name; the dry run when it is saved or run reports a keyword that no longer exists. No flagging after every build |
| 3 | Users | Both QE engineers and business users: a compact list editor and a guided drag-and-drop editor |
| 4 | A step with no keyword | Allowed if possible: written as a plain sentence, built by the pipeline (4.9.3) |
| 5 | Data sets and template format | One data row per scenario for now. The template format (Excel, CSV or JSON) is a setting; all three are read back |
| 6 | Values from earlier steps | Shown, never overridden on screen |
| 7 | Output | A new test file of the framework (Robot: a `.robot` file) and a `test_case.<extension>`, the extension from the setting |
| 8 | Applications | A scenario can span several applications |

## 5. Outcome ledger: collect every data outcome (MVP)

Solution KPIs come later, but their raw data is collected from day one. Every job and every agent step writes a structured record to the store.

| Record | Captured fields (minimum) | Source |
|---|---|---|
| Job | id, kind (crawl/orchestrate/run), application, environment, command, start, end, duration, exit code, status, who started it | Job runner |
| Stage outcome | job, stage (crawl/prune/merge/plan/locate/pages/generate/run), test, status, duration, counts in/out, warnings, errors | Orchestrator `run_report.json`, crawler output |
| Step outcome | test, step, action, located element or NO_MATCH, generated keyword, run result, failure message | Plan/locate files, Robot output |
| Model call | agent, model, prompt size, response size, latency, schema-valid yes/no, retry, fallback used | Ollama calls (ingested from saved raw answers where they exist) |
| Crawl outcome | pages, states, transitions, new/removed vs previous crawl, health findings, duration | Crawler output |
| Artifact | file produced, kind, size, hash, job that produced it | Output folders |
| Human decision (later) | approve/reject/edit, by whom, on what | Approval inbox |

Rules:
* **Records are append-only**, with every original file path kept as evidence.
* **Ingestors only read pipeline outputs**; no pipeline file is edited for this.
* Where a value isn't available it is stored as missing, never guessed.

## 6. Architecture (proposed)

```
Browser UI (single-page HTML/JS)  ──  JSON API (local server, 127.0.0.1)
                                          │
      Job runner: crawler.py / orchestrator.py as subprocesses (status, logs, cancel)
                                          │
      Ingestors → outcome ledger → intelligence services (flows, coverage, diffs, feed)
                                          │
      Store: SQLite (standard library)
                                          │
      Existing pipeline in agent/src (unchanged) · Ollama (Qwen2.5)
```

Folder layout:
```
agent/intelligence/
  WORKPLAN.md
  design/      wireframe, store schema, API contract
  server/      local web server, API, job runner
  store/       SQLite schema and data access
  ingest/      readers for crawl, orchestrator and run outputs
  ui/          HTML, CSS, JS
  tests/       unittest tests
  data/        the SQLite database (local)
```

## 7. Milestones (MVP)

| # | Milestone | Covers | Acceptance |
|---|---|---|---|
| M0 | Design: wireframe, store schema, API contract, job-runner design | — | Owner reviews and approves the wireframe and design |
| M1 | Store + outcome ledger + ingestors (crawl, orchestrator, run outputs) | §5, 4.0.2 data | Ingest the existing crawl and run outputs of one application; record counts match the source files |
| M2 | Local server + shell (navigation, breadcrumb, theme, help) | 4.0.1, 4.0.4, 4.0.7 | Server starts; Playwright screenshots of every section in light and dark |
| M3 | Active application card + environment switcher | 4.0.2, 4.0.3 | Card shows real data; switching environment changes it |
| M4 | Job runner + Crawl / Orchestrate / Run + job tray + job history pages | 4.0.5, 4.0.8, 4.3.1, 4.4.1, 4.5.1 | Each action runs its own process; status, log and cancel work; finished jobs are ingested into the ledger |
| M5 | Export report | 4.0.6 | HTML and PDF exports match the screen |

## 8. Open decisions

| # | Question | Current choice |
|---|---|---|
| 8.1 | Web stack | Standard library (`http.server` + vanilla JS) for the MVP, unless the owner says otherwise |
| 8.2 | Model size | `qwen2.5-coder:3b` first, then measure |
| 8.3 | Items still "Not set" | 4.6.5, 4.6.6, 4.8 (4.6.1 built whole on 2026-10-09) |
| 8.4 | Was: the folder was git-ignored; it is now tracked in git | Owner decides when it moves into git; moving it into git set to Later by the owner (2026-10-08) |
| 8.5 | Re-crawl after a single-page scan (4.3.8) | Decided 2026-10-08: bounded re-crawl from that page, two choices: (1) this page only (default): its own states and transitions, links to known pages recorded, not followed; (2) from here, N levels: also follow into pages that are new or whose entry scan changed. Results merged into the existing crawl at page level: the page's current results are replaced by the new ones and the old ones move to history (only the new locators are current; history is for failure analysis only). Site list and app index updated; tests routed through the page flagged "needs rebuild". Plus a drift check job: scan each known page's entry state without clicking, list the changed pages to choose from. Needs a crawler mode: start URL, depth limit, merge into an existing output History keeps only the last few versions per page (setting, default 5); older ones are deleted. Pages of one page type (e.g. product detail pages): a rescan or drift on one of them is checked against its type; when the type itself changed, re-crawl the type's fully crawled pages and re-scan its light pages, not every page of the type separately. Drift is judged on the kinds of controls (page-type signature), not on product text, price or stock |
| 8.6 | Variants within one page type (product pages with promotions, grouped / bundle offers, recommendations) | Noted 2026-10-08, lowest priority (4.3.9): a page type = core (control kinds on most of its pages, e.g. >= 80%) + optional sections (seen on some pages, with example pages). Drift = core changed or a section never seen in the type; an optional section appearing or missing is not drift. A light page showing an optional section the type's fully crawled pages lack is crawled fully too (full pages chosen for variety, not order), so its interactions get states and locators. Steps that use an optional section carry a data requirement ("a product with a bundle offer") with example products from the crawl; locator checks run only on pages that have the section. Personalised / rotating sections (recommendations) are volatile: never drift, not used as step evidence unless a step targets them, tile locators not tied to a product name. Needs crawler changes |

## 9. Build status (2026-10-09)

| Area | Sub-features | State |
|---|---|---|
| Global shell | 4.0.1–4.0.8 | Built |
| Command Center | 4.1.1 application portfolio, 4.1.2 cross-app alerts, 4.1.3 recent activity | Built (4.1.1: 2026-10-08; 4.1.2, 4.1.3: 2026-10-09) |
| Crawl jobs, application map, crawl health, crawl configuration | 4.3.1, 4.3.2, 4.3.5, 4.3.6 | Built (map: 2026-10-08; health and configuration: 2026-10-09) |
| Live model build through the platform | foundations | Verified 2026-10-08: change_region, 97 s, 13/13 steps located |
| Test list = orchestrator's batch rule | 4.4.1, 4.5.1 | Fixed 2026-10-08: listed with `orchestrator.find_test_cases`; Product_search no longer shown as "single only" (3 of 3 tests in batch) |
| Test cases and test data | 4.4.6 editor + upload, 4.4.7 test data editor; test case format with inferred actions | Built 2026-10-08 |
| Build End at, results after execution, duplicate tests | 4.4.8, 4.5.7, 4.4.5 | Built 2026-10-08 |
| Element catalog, locator health, upload column mapping | 4.3.4, 4.4.4, 4.4.9 | Built 2026-10-08 |
| Application KPIs, intelligence feed | 4.6.1, 4.6.2 | Built 2026-10-09 (`qeip/insights.py`); KPI snapshots after every crawl, build and run job |
| Integrated recorder, scan one page | 4.3.7, 4.3.8 | Built 2026-10-09: recorder capture copied without the extension (`agent/src/record_page/`, `page_recorder.py`); crawler one-page mode with page history (`crawl_url`, `adopt_scan`); scan inbox, re-crawl, needs-rebuild flags. Not built: the drift check job, 4.3.9 variants |
| Automation Build | 4.4.1 build jobs, 4.4.2 assets + keyword reuse, 4.4.3 test data + data rules | Built |
| Execution | 4.5.1 run jobs, 4.5.2 run results, 4.5.3 failure triage, 4.5.4 readiness | Built |
| Administration | 4.7.1 applications / environments / identities, 4.7.2 agent configuration (all parameters as forms), 4.7.3 models, 4.7.4 audit + ledger, 4.7.5 settings + schedules | Built |
| Flakiness, telemetry, reports | 4.5.5, 4.6.5, 4.6.6 | Built 2026-10-09 (`qeip/run_history.py` shared by `flakiness.py`, `telemetry.py`, `reports.py`) |
| Review follow-ups (owner, 2026-10-09) | 4.5.8, 4.7.7, 4.7.8 and fixes | Built 2026-10-09: Browser library runs (job env `PLAYWRIGHT_BROWSERS_PATH` = the shared cache: its own copy is past Windows' 260-character path limit); Application KPIs use the Flakiness & quarantine rule; crawl health routes renamed `/api/crawl-health/<app>`; readiness events carry env and status; a run of all tests with quarantined tests stays one batch (orchestrator `--exclude`); several frameworks in a workspace with framework runs; health checks can open pages reached through journeys and flows (the crawler's PageCrawl); first-party hosts per application (crawl config `first_party_hosts`); release reports also as PDF; sign-in and roles; secret-looking files never shown by the file viewer |
| Failed builds (owner, 2026-10-09) | 4.4 build jobs | Built 2026-10-09: a failed build says what failed - orchestrator `failure_report` (run_report "failure": stage and its number, each failing step with its text, blocking, attempts, cause, fix-in, suggestion, the model's rejected answers, whether its page was crawled; the stage log's last lines when no step explains it); a failure that is a step's builds the steps before it as the test (`build_partial`: test_case.partial.json, its objective marked PARTIAL BUILD; the failed attempt kept in generated/<test>/failed/); the job page shows a "What failed" card per test, the step table a NOT_BUILT row per failing step, the feed names test, stage and step. Job logs found again after the folder moved |
| Scan a Chrome tab (owner, 2026-10-09) | 4.3.8 | Built 2026-10-09: Scan one page › A page open in Chrome - for a page no address reaches (a checkout step, a dialog open): Open Chrome (debugging port `scan.browser_port` on 127.0.0.1, profile `data/scan_browser/<app>`; Chrome or Edge, not Playwright's Chromium, which never finishes the attach), the open tabs listed, Scan this tab -> `agent/src/tab_scanner.py --scan` scans it as it is (nothing opened, clicked or closed) into the scan inbox (origin "tab"). The everyday Chrome cannot be read: Chrome 136+ allows a debugging port only with a profile of its own |
| Outcome ledger | §5 | Built (jobs, stages, steps, model usage, artifacts, events, audit) |
| Automation Scenario Builder | 4.9 (separate section, §4.9) | Built 2026-10-09: 4.9.1–4.9.9 (keyword catalog, keyword usage, scenario editor, steps in words, test data, output and run, missed-step suggestions, duplicate scenario checker); a scenario built in the platform passed a dry run and a live run on a public demo shop. Not verified end to end: a step-in-words build on a real application (needs a crawl of that application) |
| Housekeeping | retention (4.7.5), screen smoke test, solution KPIs (4.6.3) | Built 2026-10-09: clean-up of `data/` at start-up and daily with a Storage panel; `tests/test_ui_smoke.py` opens every screen of the menu and each tab in Chromium (no script error, no API 500, no "Could not load"); solution KPIs with a proposed metric set. Version history of the platform folder: not done (owner's choice) |

Decision D1 (design §6.2), taken 2026-10-08: planner, locator and Robot generator constants are overridden for the platform's jobs through `QE_AGENT_OVERRIDES` (`qe_common.apply_overrides`), so every agent parameter edited in the UI is now applied.
