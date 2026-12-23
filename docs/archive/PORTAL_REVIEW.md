Archived 2026-12-10: historical; superseded by `agent/intelligence/design/DESIGN.md` (the current design) and the portal itself.

# BayOne VALIQE portal — review of the remaining screens

Reviewed 2026-10-26 against the live platform (http://127.0.0.1:8765) and the real data: app **the app** (crawl 20261026-004120-b32848, 1,947 pages), framework **C:\Vignesh\ECommerce-Framework**, tests **Logged_in** (last run PASS) and **purchase_test** (last run FAIL).

**Menu since this review (30 Nov).** This file is a dated snapshot, kept for its findings. Three screens it covers are no longer menu items: **Automation assets** and **My work** were removed (NEW-153, NEW-165); **Locator health & self-healing** (section 2.2) is now the Locators tab of **Crawl health and locators** (NEW-155); **Approvals** is for administrators only (NEW-167). Where a section below names one of them, read it as describing that content, not a menu entry.

Already reviewed and fixed earlier: Application Discovery (all screens), Test cases, Test data. Build jobs was reviewed and parked (section 2.1).

**How to use this file.** Each recommendation has an ID (for example `LOC-C`). Pick one and say "do LOC-C". Columns:
- **Size**: S = a few hours, M = about a day, L = several days.
- **Type**: bug = wrong or misleading today; improvement = works but could be clearer or better; feature = new capability.
- ✔ = the evidence was checked a second time against the code or data while writing this file. The rest rely on the reviewers' evidence (file:line, API responses), which is quoted.

---

## 1. Fix these first (they cut across screens)

| # | Problem | Where | IDs |
|---|---|---|---|
| 1 | **Secrets in clear text.** The Robot `log.html` / `output.xml` links serve the password, card number, gift card number and PIN in plain text ✔. Failure triage shows the same log lines unmasked and sends them to the model. Duplicate tests and the scenario Test data tab show passwords too. | Run results, Failure triage, Duplicate tests, Scenario editor | RES-A, TRI-A, DUP-B, SCN-C |
| 2 | **Locator self-healing is blind and cannot write.** The evidence folder `agent/input/pages` is empty ✔, so "49 of 51 healthy" means "no evidence". Approve/Save look for `${NAME}  value`, but the framework writes `${NAME}=  value` ✔, so every heal fails. It also ignores the hand edits the publisher recorded. | Locator health | LOC-A, LOC-B, LOC-C |
| 3 | **Opening a page writes data.** `GET /api/kpis/{app}` saves a KPI snapshot ✔. `GET /api/readiness` writes an event and makes a live call to the site. Snapshots taken mid-build or mid-crawl create false "pass rate dropped 47 pts" alerts. | KPIs, Alerts, Readiness | ALR-A, KPI-B, RDY-B |
| 4 | **Run results mislead.** The keyword shown for a step is looked up by label before index ✔, so sub-steps show the wrong keyword in jobs, triage and flakiness. A run can be FAIL with every step PASS. A run with 3 of 36 steps run reads PASS. | Run jobs, Triage, Flakiness | RUN-A, RUN-B, RUN-C |
| 5 | **Two "active frameworks".** Frameworks › Make active changes the catalog and scenario builder, but builds still publish to `agent/framework.json`. Settings still says builds publish to `agent/output`. | Frameworks, Settings, Assets | FW-A, FW-B, SET-B |
| 6 | **The Scenario Builder assumes another framework layout** (`Apps/<app>/Pages`, Excel data). In ECommerce every page is typed "Shared", no application is found, steps in words cannot be built, and a scenario's data is written as `.xlsx` while the framework reads JSON ✔. A scenario passes the dry run and then fails at Suite Setup. | Keyword catalog, Scenario editor | KWC-A, SCN-A, SCN-B |
| 7 | **Numbers disagree between screens.** Step pass rate is 51.4% on Portfolio but 97.4% on KPIs, from the same data. Coverage is 1.2% on Portfolio but 0% on KPIs. Planner "failed calls" is 128.9%. Build success is 94% while first-run pass is 12%. | Portfolio, KPIs, Solution KPIs, Reports | PF-C, SOL-A, SOL-B, REP-A |

**Suggested order:** RES-A → TRI-A → LOC-C → LOC-A → LOC-B → RUN-A → ALR-A / KPI-B / REP-C (one change) → FW-A → SCN-A → PF-C. After that, the S-size bugs in each section are quick wins.

---

## 2. Automation Build

### 2.1 Build jobs (`#/build/builds`) — reviewed earlier, parked by the owner

The owner wants deeper scrutiny here: the orchestrator stages, build quality and reliability, not only the screen. These are the suggestions given at the time.

Evidence: 37 the app builds (32 done, 4 failed, 1 cancelled). The plan stage takes about 174 s of a 4–6 minute build. Builds read "BUILT" while their follow-on runs failed.

| ID | Change | Size | Type |
|---|---|---|---|
| BLD-A | History rows show the tests, end time, steps located, the follow-on run's PASS/FAIL and the failing stage | M | improvement |
| BLD-B | Live stage strip from the log's `[stage] ... ok (Xs)` lines, with an estimate | M | feature |
| BLD-C | Failure card for builds with no run report: exit code and log tail (e.g. 20261023-010907 crashed on FileNotFoundError saving claude_usage) | S | bug |
| BLD-D | Build again (same options, start-at) | S | feature |
| BLD-E | Compare with the previous build: steps located, stage times, supervisor fixes, .robot diff | M | feature |
| BLD-F | History search, filter and paging | S | improvement |
| BLD-G | Start form: test search; quick picks (failing, not built, flagged by the crawl's tests_to_rebuild); a crawl picker instead of a free-text scans folder | M | improvement |
| BLD-H | Time by stage and its trend | M | feature |

### 2.2 Locator health & self-healing (now the Locators tab of Crawl health and locators, `#/disc/health/locators`; was `#/build/heal`)

**Today.** 51 locators: 49 healthy, 2 fragile, 0 failing. Every proposal says "re-crawl its page" and offers 0 candidates.

**Bugs**
- The evidence comes from the build's absolute scan paths under `agent/input/pages`, which is now empty ✔. The latest crawl in `agent/output/crawl/the app` is never read.
  - Read-only, the reviewer ran the locator check against that crawl and got evidence for 17 locators. Several are absent from every scan (for example `Home::COUNTRY_DROPDOWN`, and the Article `CHECKOUT_BUTTON`, `REWARD_BALANCE` and `SUMMARY`). All of them show "Healthy" today.
- The page-type check never runs, so "ambiguous" and "data template" can never appear.
- The variable parser accepts `${NAME}  value` only. The framework writes `${NAME}=  value` in 7 of 8 resources ✔, so Approve, Save and re-apply after a build all fail. Re-apply fails silently.
- The screen shows the build's selector, not the one the framework runs, and ignores the 5 hand edits in `.agent/manual_edits.json`.
  - `CHECKOUT_AS_GUEST_BUTTON` is flagged "fragile" for a selector that was already hand-replaced.
  - If heals worked, they would overwrite those hand edits.
- purchase_test' FAIL is attributed to no locator.
  - The run report says step 1.1 failed on `#countryDropdown`.
  - The real `output.xml` shows the first failure inside `Click Product`.
- Revert removes the fix record and audits success even when the file could not be reverted.
- After any approve or revert, the list loses its app filter.

**Recommendations**

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| LOC-A | Read evidence from the app's latest crawl (`app_data.source(app)`), name that crawl and its time, and add a "no evidence" state instead of "healthy" | 34 of 51 locators have no evidence; 17 do, from the current crawl | M | bug |
| LOC-B | Show the value the framework actually runs, mark hand-edited locators, assess that value, and require a confirm before overriding a hand edit | 5 hand edits ignored | M | bug |
| LOC-C | Accept `${NAME}=`, `${NAME} =` and the space form; show a fix that could not be re-applied after a build | Every heal fails today ✔ | S | bug |
| LOC-D | Approve/Save shows file, old line, new line and backup before writing; Revert fails visibly when the line has changed | No diff today; Revert can report false success | S | improvement |
| LOC-E | When the last run failed and no step maps to a locator, take the failing keyword and `locator('…')` from output.xml | purchase_test FAIL shows 0 failing | M | bug |
| LOC-F | Count `>> nth=` and `iframe >> nth=` chains as fragile | The three payment iframes (`iframe >> nth=4/5/6`) show as healthy | S | bug |
| LOC-G | Keep the app filter on the responses after a fix or revert | Shows every app's locators afterwards | S | bug |
| LOC-H | Build the resource file name with `page_file_stem`, as the publisher does | Latent: page names with `&`, `.`, `/` | S | bug |
| LOC-I | History: one entry per job; show NOT RUN and NOT BUILT as distinct marks | Same job listed twice; "last 3 runs" is not 3 runs | S | improvement |

### 2.3 Duplicate tests (`#/build/dupes`)

**Today.** Compares 7 tests and finds 1 pair (Logged_in ↔ purchase_test, "the same first 7 steps").

**Bugs**
- **It misses the real duplicates.** Returns Process ↔ Returns Process1 is not reported: same objective, same order number, same expected tracking number, word containment 1.0. Returns and Abstract ↔ Logged_in are missed too. The 0.9 Jaccard rule was made for short workbook rows.
- **The step lists show the password, gift card number, PIN and card number.**
- "The same first 7 steps" hides that 20 of Logged_in's 33 steps are identical to purchase_test steps.

**Recommendations**

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| DUP-A | Add a "same intent" rule: word containment ≥ ~0.85 plus a shared objective, expected result or data | Catches RP↔RP1 (1.0), RP/RP1↔Returns (0.87), Abstract↔Logged_in (0.95) | M | bug |
| DUP-B | Mask secrets in the step lists (the shared `schema.SECRET_KEY` rule) | Password, card and PIN shown | S | bug |
| DUP-C | Report total shared steps as well as the prefix ("20 of 33 identical") | The bigger reuse is hidden | S | improvement |
| DUP-D | List tests that share an objective but differ in steps ("objective probably copied") | Manish-1 (order placement) carries the returns objective | S | feature |
| DUP-E | Show built / published / last run per test in each pair, with a link to compare | "Keep one" without context | S | improvement |
| DUP-F | Rare-word blocking for candidate pairs, cached by file mtime | O(n²) on every request; the 4,000-test target is about 8 M comparisons | M | improvement |

---

## 3. Command Center

### 3.1 Application portfolio (`#/cc/portfolio`)

**Today.** the app: 2 of 7 tests built, step pass rate 51.4%, 2,139 states / 1,947 pages, 26 states on test routes (1.2%), health FAIL.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| PF-A | Divide the pass rate by executed steps (PASS/FAIL/WARN) and show "N not run" | Today 37/72 = 51.4% counts NOT RUN; hover says "steps executed"; KPIs say 97.4% | S | bug |
| PF-B | Count only states in the current crawl; say "routes point to an older crawl — rebuild" | All 26 route states are from an older crawl (renamed pages); KPIs say 0% | S | bug |
| PF-C | One shared function for pages, pass rate and coverage (Portfolio, KPIs, Reports) | Fixes PF-A and PF-B and the 1,947 vs 1,881 pages difference | M | bug |
| PF-D | Show "needs rebuild" on the card (the KPI data already lists Logged_in and purchase_test) | Not shown | S | improvement |

### 3.2 Application Alerts (`#/cc/alerts`)

**Today.** the app: 2 errors and 50 warnings in 7 days, mostly noise.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| ALR-A | Save KPI snapshots only when a crawl, build or run job finishes, never on page read or mid-job | All four "Pass rate dropped 47.4 pts" alerts and "coverage dropped 41.7 pts" come from mid-build or mid-crawl snapshots | M | bug |
| ALR-B | One alert per job: no "scan failed" + "page scanned: failed" pair; no alert for a cancelled job | 8 duplicate pairs; 5 "cancelled" warnings for user actions | S | bug |
| ALR-C | Resolve run and test alerts when a later run of the test passes | Logged_in passed 10-23 03:06; its 5 older "Run failed" alerts are still open | M | improvement |
| ALR-D | Hide the per-app chips and the "apps with alerts" tile when one app is selected; count failed runs under "Errors only" | They always show 0 or 1; failed runs are warnings, so Errors only hides all 10 | S | improvement |

### 3.3 Recent agent activity (`#/cc/activity`)

**Today.** 65 the app jobs in 7 days. Of 14 runs, 10 failed.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| ACT-A | Add the "concrete" and "suite" job kinds to the labels and the filter | Raw "concrete" tile; cannot filter | S | bug |
| ACT-B | Show the follow-on run's result in the build row: "BUILT → run FAIL" | Builds 19/22 look healthy next to 10/14 failed runs | M | improvement |
| ACT-C | A crawl that ended with exit 3 is a warning with its unfinished count | 66 unfinished pages reported as plain info | S | bug |
| ACT-D | Drop the "By" column while sign-in is off | "local" on 65 of 65 jobs | S | improvement |

---

## 4. Insights

### 4.1 Application KPIs (`#/ins/appkpi`)

**Today.** 2,139 states, flows 0, pass rate 97.4%, coverage 0.0%.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| KPI-A | Show tests passed (1 of 2) and NOT RUN steps next to the step rate | 97.4% while purchase_test stopped at step 2 | S | improvement |
| KPI-B | Deltas against the previous **complete** crawl (with ALR-A) | "+1,740 since the last change" is against a mid-crawl 399; the real change is +104 | M | bug |
| KPI-C | Match route pages to crawl pages by URL, or say "tests need a rebuild against the new crawl" | Coverage is 0% only because pages were renamed | M | bug |
| KPI-D | Hide the Flows card (or explain it) when the app has no journeys; prompt to crawl for an app with no data | Flows always empty; the second app all "—" | S | improvement |

### 4.2 Intelligence feed (`#/ins/feed`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| FEED-A | Filter by app after the job's app is filled in | The the second app feed shows 3 the app runs and 3 the app builds | S | bug |
| FEED-B | Add "concrete" and "suite" to the job words, links and app back-fill | Link `#/20261024-003152-…` is broken; title "concrete finished"; no app | S | bug |
| FEED-C | Readiness OK and "pending" scans as info, collapsed; readable kind names in the filter | 9 "Local readiness: OK" in the first 50 items; raw kind keys | S | improvement |

### 4.3 Solution KPIs (`#/ins/solkpi`)

**Today.** Builds 94.3%, steps located 97.9%, first-run pass 12.1%, model failed calls 11.9%.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| SOL-A | Planner calls = sum of `batches[].attempts`, failed = `failed_attempts`; recompute old rows | `metadata.attempts` is the per-batch maximum (3), giving 116 failed of 90 calls = 128.9% | S | bug |
| SOL-B | Pair each build with its own run (same id prefix) and add "built and passed" | Two builds share one run; 94% built next to 12% passing hides the problem | S | bug |
| SOL-C | Trend rows labelled by date range, or by calendar ISO weeks | Builds from 10-22 and 10-23 (ISO week 43) shown under W42/W44 | S | bug |
| SOL-D | Drop the dead `planner / model "?"` row and old OneDrive log links | Old metadata | S | improvement |

### 4.4 Execution telemetry (`#/ins/telemetry`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| TEL-A | "Last message" = the newest failure; group by step text, not step number | It shows the oldest message, and steps renumbered between builds get mixed | S | bug |
| TEL-B | Count "Not built" separately from "Failed" | 54 of 76 "failed steps" never ran | S | bug |
| TEL-C | Find a failure's page by URL in the current crawl | Page type is "(unknown)" for all 76; `home` and `app_home` are split | M | improvement |

### 4.5 Reports (`#/ins/reports`)

**Today.** No reports written. The page once judged an application (a release verdict); that concept was removed on 28 Nov, so the findings that only concerned it (REP-A, REP-B, REP-C, REP-D) no longer apply.

---

## 5. Automation Scenario Builder

**Root cause for most findings:** the builder assumes the `Apps/<app>/{Pages,Flows,Data}` layout with Excel data. Of the 4 frameworks, only Other-Framework has it. ECommerce, SAP and WMS use `Resources/pages` and JSON data. It should read the layout from `published_dirs()` and the framework's `config.json`.

### 5.1 Keyword catalog (`#/asb/keywords`)

**Today.** 84 keywords in 12 files, no parse errors.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| KWC-A | Type pages and tests and find the app from `published_dirs()` and `framework.json`, not the `Apps/` layout | All 8 page files are typed "Shared"; no applications; the editor's Suggestions are switched off as a result | M | bug |
| KWC-B | Fix the sticky detail panel (its wrapper is only as tall as the card) | The detail is off-screen for any keyword lower in the list | S | bug |
| KWC-C | Show page-resource `*** Variables ***` locators as "Elements" | Element count is 0; searching by element finds nothing | M | improvement |
| KWC-D | Track `Get Data` sources inside suite-local keywords | purchase_test' values don't show | M | improvement |
| KWC-E | Flag resources imported by nothing (`Resources/Web/Web.resource`, 20 keywords); list only folders that exist | Orphan resource looks normal; the subtitle names a missing `Apps` folder | S | improvement |

### 5.2 Keyword usage (`#/asb/usage`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| KWU-A | Say what "unused" counts, split "in an imported resource" vs "in an orphan resource", and link to the built files | "27 unused" here vs "3 unused" in Assets, for the same framework | S | improvement |
| KWU-B | Apply the app filter after the "Include scenarios" toggle | Latent bug (usage.js:57-60) | S | bug |
| KWU-C | Title each case by its suite file when test names repeat | Both tests are named "Generated Test" | S | improvement |

### 5.3 Scenario editor (`#/asb/scenario`)

**Today.** One saved scenario ("Test1", 0 steps). The reviewer simulated a 19-step scenario in a scratch folder.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| SCN-A | Write data in the framework's format (`TEST_DATA_FORMAT`: `{"Data":[row]}` JSON, or .xlsx), and accept that format in the template and upload | Always writes `<name>.xlsx` ✔; Suite Setup then fails "Test data file not found"; uploading the framework's own JSON imports nothing | M | bug |
| SCN-B | Steps in words: take the app and publish folders from `published_dirs()`/`framework.json` | The app picker is empty, so every step is blocked; it reads `Apps/<app>/Tests/generated` | M | bug |
| SCN-C | Mask secret fields: no examples in the placeholder, masked in the API, never stored in clear; use the shared `schema.SECRET_KEY` rule | The real password and PIN appear as examples; the editor's own rule misses card number and security code ✔ | S–M | bug |
| SCN-D | Choose `Get Data` or `Get Secret` per field from what the framework's tests call | Generated `Get Secret Password` fails: the framework has no `.env`, and its tests use `Get Data` | S | bug |
| SCN-E | Fall back to Common Test Data columns; learn column names from suite-local keywords | App URL becomes a required field; "Email Field" instead of `Email` | M | improvement |
| SCN-F | Leave data plumbing (Get Data, Capture Evidence, Set Data) out of sequence evidence; add a "no steps" blocker; bind earlier results only by a specific name | The only suggestion is noise; an empty scenario can be written; `${value}` could bind to the wrong step | S | bug |
| SCN-G | Make a scenario from another framework read-only | It could relink to keywords of the same name | S | improvement |

### 5.4 Duplicate scenario checker (`#/asb/dupscen`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| DSC-A | Compare business steps only (drop Get Data, Capture Evidence, Set Data) and expand suite-local keywords | Logged_in's 26 business steps give 0 matches; purchase_test' 3-keyword flow can never match | M | bug |
| DSC-B | Say "no steps yet" for an empty scenario; handle errors | "No scenario repeats…" shown for a 0-step scenario; the spinner hangs forever on error | S | bug |
| DSC-C | Read the scenarios once per request | O(n²) file reads | S | improvement |

---

## 6. Execution

Verified: run jobs execute the published framework suites (the old `agent/output` bug is gone here). Results go to `agent/generated/<test>/` and are overwritten on every run.

### 6.1 Run jobs (`#/exec/runs`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| RUN-A | Look up each step's keyword by step index first, then label; flag or re-ingest old rows | Label first ✔ gives the wrong keyword on sub-steps (e.g. "Click Sign In" shown as "Enter Email 2"); jobs, triage and flakiness inherit it | S | bug |
| RUN-B | When Robot fails, attribute the failure to a step, or add a "failed outside the mapped steps" row | Two runs are FAIL with all 36 steps PASS (rewards dropdown timeout) | M | bug |
| RUN-C | A "partial" result: "PASS (3 of 36 ran)" | purchase_test PASS with 18 NOT RUN and 15 NOT BUILT | S | bug |
| RUN-D | "Open result" opens that job's result, not the latest | Opens a PASS from a job that failed | M | bug |
| RUN-E | Run again / Rerun failed / Triage this run buttons in the job detail | Only Cancel exists | S | feature |
| RUN-F | Tests that place real orders or write data: warn on the run form and show what was written (Order Number) | purchase_test places a real order per iteration; "All tests" + "Parallel" are offered without a word | M | feature |

### 6.2 Run results (`#/exec/results`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| RES-A | Mask secret values before serving log.html, output.xml and `/api/raw` (or make the framework use `Fill Secret` and `Set Log Level NONE`); at least warn before opening | Password, card, gift card and PIN in clear ✔ | M | bug |
| RES-B | Show "result older than the current suite" when the suite changed after the run | purchase_test shows a 10-22 FAIL; the suite changed 10-23 | S | bug |
| RES-C | Call them "Screenshots", show only this run's, newest first | "Failure screenshots (8)" on a PASS run; oldest kept | S | bug |
| RES-D | Link the evidence document (`RESULT_FORMAT: word` → .docx) | Exists, not linked | S | improvement |
| RES-E | Newest result across platform runs, framework runs and the framework's own output.xml | A failing VS Code run was newer and not shown | L | feature |

### 6.3 Failure triage (`#/exec/triage`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| TRI-A | Mask secrets in triage items before the UI and the model: "Fills the text" lines, `${…}` assignments of secret columns, card/PIN/CVV patterns | Today's mask catches only `password=…`; card numbers and `${LOGIN_PASSWORD}` pass through, and can be sent to Claude | M | bug |
| TRI-B | Open on the newest run **with failures**; filter sources by app | Opens on a PASS ("Nothing to triage"); lists SAP and WMS output files under the app | S | bug |
| TRI-C | A rule for locate NO_MATCH / NOT BUILT ("fix the test case or crawl"); group by root step and message | One cause is split into 3 groups by wrong keywords | S | improvement |
| TRI-D | Keep each run job's output.xml and triage it with keyword chain, log and screenshots | Platform runs have none of these | M | improvement |

### 6.4 Local readiness (`#/exec/env`)

**Today.** Overall OK. Each visit takes 7.4 s.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| RDY-A | Split "Ready to run" from "Ready to build". Ready to run checks the framework's venv, Browser and node, data files and secret columns filled. Only it decides the run status | It checks build tools and Ollama; Browser is not checked; a model failure turns runs FAIL | M | improvement |
| RDY-B | Show the last result and its time; check only on "Check again"; record only changes | 7.4 s and an event on every visit | S | improvement |
| RDY-C | Scope "Built tests" to the app | Not app-scoped | S | bug |

### 6.5 Framework runs (`#/exec/suites`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| FWR-A | One test identity for both run paths (map suite files to test cases via the publisher's `.agent` state) | The same test is counted twice in flakiness and history; quarantine in one screen doesn't apply in the other | M | bug |
| FWR-B | Set the job's app when "from the test's folder" is chosen (or list `app IS NULL` jobs) | Those runs would be hidden under the app | S | bug |
| FWR-C | Publish suites with the test case name as the Robot test name (generator — Build) | Every test is "Generated Test" | S | improvement |
| FWR-D | "Rerun failed" (`--rerunfailed`) | The framework's run.ps1 has it; the platform doesn't | S | feature |

### 6.6 Flakiness & quarantine (`#/exec/flaky`)

**Today.** All 7 tests are "too few runs".

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| FLK-A | Restart the window only when the suite's content changed, not on every build | Each build leaves at most 1 run, so it can never compute. Logged_in had 10 runs, 2 of them likely flaky | M | bug |
| FLK-B | `min_runs` about 5; no quarantine suggestion below it | 2 runs give "flaky 100%, quarantine" | S | improvement |
| FLK-C | A "too few runs" tile with "run N more times" | Today's main state has no tile | S | improvement |
| FLK-D | Leave out partial PASS runs; merge framework-run results (with FWR-A) | Inherits RUN-C and the split identity | M | improvement |

---

## 7. Administration

No secrets were found in any admin response. `agent/crawl_configs` has no credentials file.

### 7.1 Applications & environments (`#/admin/apps`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| APP-A | Show crawled pages and states beside "Configured pages / journeys" | the app shows 0/0 next to 1,947 crawled | S | bug |
| APP-B | Store only environment overrides, so "default" follows the crawl config (or flag a URL that differs) | A saved default keeps an old start URL | M | bug |
| APP-C | Move the new-app template to JSON under `agent/crawl_configs/`; narrow `"pay"` | Hardcoded in Python; substring "pay" blocks Payment and PayPal | S | bug |
| APP-D | "Site mode" on the Create form | the second app crawls only its start page | S | improvement |
| APP-E | Archive / delete an application (move to `Archieve/`, with an audit row) | Done by hand today | S | feature |
| APP-F | Link "Last crawl" to its job, with finished / total pages | Only a time today | S | improvement |

### 7.2 Frameworks (`#/admin/frameworks`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| FW-A | Show "Builds publish to: …" (from `framework.json`) and warn when the active framework differs | After a switch, catalog and builds point to different frameworks with no message; keyword reuse silently turns off | S | bug |
| FW-B | One source of truth: Make active offers to update `framework.json`, or two clearly named roles | Three "framework" settings today | M | improvement |
| FW-C | `frameworks.active` in Settings: a select of found frameworks (or read-only) | Free text, no check | S | improvement |
| FW-D | Disable Hide on the active framework | It would vanish from Framework runs | S | bug |

### 7.3 Users (`#/admin/users`)

**Today.** Sign-in is off.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| USR-A | Pass `auth.session_hours` to the page | Always shows 12 h | S | bug |
| USR-B | Confirm role changes; warn "you will be signed out" when changing your own password or role | Signs out without warning; no confirm | S | improvement |
| USR-C | Active sessions list with "sign out all" | None | M | feature |

### 7.4 Agent configuration (`#/admin/agents`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| AGT-A | Badge by backend: "Claude (sonnet)" for Supervisor, "local model" for planner and locator | Supervisor says "uses the local model" | S | bug |
| AGT-B | Read-only "Model routing" card from `model_config.json` (activity, model, escalation); editable later with an audit row | Six activities use Claude; nowhere visible | M | feature |
| AGT-C | Align crawler run-option ranges with the crawl config form | depth min 1 vs 0; minutes int 1–240 vs float 0.5–1440; states 500 vs 1000 | S | bug |

Also visible here: all six supervisor stages are set to `fix`, so every build calls Claude at every stage. That is the owner's choice; it's noted only because it costs time and Claude usage.

### 7.5 Models (`#/admin/models`)

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| MOD-A | Call Ollama at `127.0.0.1` (or in parallel with a short timeout) | 4.5 s per page load: `localhost` costs about 2.1 s per call here; readiness uses the same code | S | bug |
| MOD-B | "Used by the agents": one row per activity from `model_config.json`, plus the triage model | Shows only planner and locator; the local model is set in 4 places | M | improvement |
| MOD-C | A Claude card: CLI found, model, plan vs API key | No Claude status although the supervisor runs every stage | S | feature |
| MOD-D | No latency test for embedding models (`nomic-embed-text`) | Likely to fail (unverified) | S | improvement |

### 7.6 Audit log (`#/admin/audit`)

**Today.** 201 audit rows, 176 events, 105 jobs. Coverage of actions is good and no secrets were found.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| AUD-A | One row per job (started → finished, status, link) | Each job appears 3 times; about two-thirds of the view is job noise | M | improvement |
| AUD-B | Split the filter into "Configuration" and "User actions" | "Configuration changes" shows job starts and page scans | S | bug |
| AUD-C | Search in SQL over all rows; paging, date range, actor, CSV export | Search covers only the newest 300 rows | M | feature |
| AUD-D | Mask secret `--variable` values before storing a job command; stop returning `command` | A future `PASSWORD:` variable would be stored and served in clear | S | bug |
| AUD-E | Remove "Solution KPIs defined later" | Solution KPIs is built | S | improvement |

### 7.7 Platform settings (`#/admin/settings`)

**Today.** Every setting is read by code; all values are defaults. Storage is 24.3 MB.

| ID | Change | Why | Size | Type |
|---|---|---|---|---|
| SET-A | Accept `report` schedules on save | Offered and documented, but rejected ✔ ("kind must be crawl, build or run") | S | bug |
| SET-B | "Where things are": the real publish root and the active framework, instead of "Published files: agent/output" | Stale folder, the third time | S | bug |
| SET-C | Validate schedules (app and env exist); selects for `defaults.app`, `defaults.env`, `frameworks.active`, `triage.model` | Bad values fail only when the schedule fires | M | improvement |
| SET-D | Group tabs or an anchor list; show overridden values first | One 5,500 px page with a single Save | M | improvement |

---

## 8. Notes on this review

- **Data written while reviewing.** Two GET calls added rows the same way opening the pages does (see 1.3): one KPI snapshot for the second app. Readiness and Models were opened as well. Nothing else was written, and no framework file was touched.
- **Not verified:** how some screens look in a browser (Command Center and Insights were checked through the API only); the Framework runs app-filter bug (no suite jobs exist yet); whether any framework keyword depends on the run's working folder.
- **Pending in this session:** the Test data changes (Test data screen, shared secret rule, run-written and unused columns) are not committed yet.
