# Handover: Enterprise Robot Framework (agentic QE pipeline)

> Archived: dated 7 Oct 2026, kept for history only; not maintained.

> **Historical document (written 2026-10-07).** The product has since become framework-neutral: it publishes into
> Playwright TypeScript, JavaScript or Python projects as well as Robot Framework (Browser library). The text below
> describes the Robot Framework-first design as it was; current descriptions are `README.md`, `PRODUCT.md`,
> `agent/intelligence/README.md` and the framework maps in `agent/src/framework_maps/`. Files it names that are
> not in git are not part of this repository. Do not follow its commands without checking them against the README.

Written 2026-10-07, for the person and the Claude Code session taking this project over.
Read this first, then `AGENTS.md` (the rules every coding agent must follow) and `readme.md`
(usage, crawler and pipeline details).

---

## 0. The whole solution

Where the rest of the context lives: `Solution Overview.docx` (repository root, untracked: the text for the
solution's images, one summary plus one per process), `agent/TEST_CASE_GUIDE.md` (how to write a test case),
`docs/archive/agentic_QE.md` (the original brief) and the product vision (0.3). Sections 1-9 are newer than the overview:
where they differ (planner batches, crawl-based routing, test data markers), sections 1-9 win.
The test scripts the pipeline generates are independent of the host Robot Framework project in this repository.

### 0.1 Solution overview

*From an application to executable automation scripts.* Code does the work that must be exact (exploring,
scanning, matching, generating). A small local model is used only for judgement calls, and every answer it
gives is checked against evidence.

| # | Process | What it does | Phase | Status | Model? |
|---|---|---|---|---|---|
| 1 | Crawler | explores the application and records every page, state, action and flow | 3 | built | no |
| 2 | Test case generator | writes test cases per page, from the crawl and from reference tests | 4 | **partly built**: reader built; constructor agent and checker designed | constructor only |
| 3 | Scan and merger | cleans each page scan, merges a test's scans into one pool of elements | 1 | built | no |
| 4 | Capability builder | turns test steps into reusable keywords (capabilities) with arguments | 1 | built | yes (3B) |
| 5 | Locator identifier | finds the element and the page state each step acts on, with proof | 1 | built | yes (3B) |
| 6 | Script generator | writes the Robot Framework page resources, tests and data, then runs them | 1 | built | no |
| - | Orchestrator | runs the stages for one test or a batch (phase 2) | 2 | built | - |

Four phases: 1 script generation, 2 orchestrator, 3 crawler, 4 test case generation. Each plugs into the
orchestrator as a stage, so nothing built earlier is reworked. Stages: `crawl (optional) -> prune -> merge ->
expand -> plan -> locate -> pages -> generate -> publish -> run` (an `identify` stage for process 2 is planned,
before `plan`).

**Design principles**
- **Code first, AI second.** Navigation, scanning, merging, validation and script generation are code. The model
  only names, maps and picks - with a JSON schema and a fixed list of choices.
- **Local and private.** `qwen2.5-coder:3b` on Ollama, on the laptop. No application data leaves the machine.
- **Evidence over guessing.** No proof means `NO_MATCH` or a keyword that fails stating the reason - never a
  silent pass.
- **Reproducible.** Temperature 0, retries with fixed seeds, the model reloaded per run: same input, same output.
- **The user's test cases are never changed.** The pipeline adapts to how people write; every generated
  artifact traces back to its source.
- **No application-specific code.** Application details live in JSON configs; the same code serves any web app.

**Process by process** (inputs -> work -> outputs)
1. **Crawler** - input: a JSON config per application (start URL, domains, form values, never-do actions such as
   delete / logout / place order, limits, workers). It opens a page (saved session, popups closed, videos / fonts /
   trackers blocked), scans it (up to 2,000 elements with roles, names, ranked locators, position), identifies the
   state (a fingerprint that ignores rotating content, prices, counts), lists the actions (links are recorded, not
   clicked), tries each, waits for the page to settle and rescans. A new state is saved with its scan, screenshot
   and the steps reaching it; it goes back by undoing the action, Escape or Back, replaying only when those fail.
   Site mode: links and sitemap feed a queue; URLs differing only in query values are one page; pages are grouped
   into page types (the first 2 of a type are crawled fully, the rest scanned); flows reach pages needing earlier
   steps (cart -> checkout -> payment); parallel workers give the same result as one. Built for unattended runs:
   waits out internet drops and "too many requests", adaptive pacing, crash recovery, a retry pass, `--max-hours`,
   resume, error snapshots. Output per page: `states.json`, `transitions.json`, scans, screenshots,
   `crawl_report.json`; per site: `site.json`, `run_summary.json`, `coverage.json`, and an exported scan library.
   Deliberately code, not an agent: a 3B model deciding navigation was judged unreliable.
2. **Test case generator** - input: crawler output, reference workbooks (.xlsx / .xlsm / .csv), later user stories.
   Three parts: **reader and identifier** (code, built: sections 1 and 4 below), **constructor agent** (local
   model, designed: adapts matched tests to the real elements and states, writes tests for gaps from recorded
   transitions, may answer "not applicable"), **checker** (code, designed: action words, test-writing rules, every
   element exists in the scans; one retry, then human review). Every generated Verify step records where its
   expected result came from: `observed` (crawler), `reference` (an existing test) or `story`. Similarity search
   only ranks candidates; it never accepts a test.
3. **Scan and merger** - input: scans from the recorder or the crawler. `dom_pruner.py` keeps interactive
   elements (16 roles), meaningful text, visible elements (text capped at 300 characters), drops empty containers,
   deduplicates by semantic signature; disabled and read-only elements are never removed. `scan_merger.py` merges
   in timeline order: an element is the same in two scans when its content and best stable selector match; each
   occurrence records the scan and the element's ARIA state. Output: `pruned.json` per scan (cached, shared by all
   tests) and `merged_elements.json` per test; a test uses about 5-15 relevant scans.
4. **Capability builder** - input: `test_case.json`. `expected_results.py` turns expected results into Verify steps
   (marked derived; they run only if their element is located, so they never fail a test); `local_Agent.py` (3B,
   JSON schema, temperature 0, up to 3 attempts) writes the capability definitions and the step mapping; code then
   validates: every step mapped once, in order, names 2-5 words in Title Case verb first (checks start with
   "Verify"), test values out of names and into arguments, argument values from the step text by code, steps share
   a capability only when they name the same target. The pages stage places each capability on the page and
   component where its element was located. Output: `capability_plan.json`.
5. **Locator identifier** - input: merged elements, test case, capability plan, `action_catalog.json`.
   `locator_agent.py`: an **evidence gate** (code) per step - right kind of element for the action, shows the
   value, names the target, operable in at least one recorded state; **narrowing rounds** (model, batches of up to
   80 elements, keeps 3 per batch, until 5 or fewer remain, at most 5 rounds); a **decision** (model, schema-
   constrained: one candidate or `NO_MATCH`) that must pass the gate and the page-state timeline; a **fallback**
   search whose pick is only an "unverified candidate" for review; **reveal actions** (an opener whose
   `aria-expanded` changed is evidence; a model guess is only a comment); **page-level checks** (loaded, title,
   URL, text). Output: `step_plan.json` with a status per step (MATCH, NO_MATCH, NOT_REQUIRED, PAGE_TEXT,
   PAGE_STATE) and diagnostics. The model never has the last word.
6. **Script generator** - `robot_generator.py` writes one keyword per capability with Browser library keywords,
   the best stable selector (role / text before CSS path), a custom dropdown option's locator built from its
   value, test data in a JSON variable file (a new data set is a new file), failing keywords for steps that could
   not be located (a suite never passes silently), derived checks as soft checks, only evidenced reveal actions
   (guesses stay comments). `page_publisher.py` merges all tests into one resource per page, keeps identical
   keywords once, renames and flags clashes; output is deterministic. Run: dry, live, or pabot in parallel.
   Output: `output/pages/<Page>.resource`, `output/tests/<test>.robot`, `output/data/<test>.json`,
   `common.resource`. Planned: because the capability and step plans are framework-neutral, generators for other
   languages and frameworks can be added.
7. **Orchestrator** - `orchestrator.py` finds the tests (one, or every test in a folder) and their scans, runs the
   stages, and caches: a scan is re-pruned only when the scan or the pruner changes (file hashes), a test is
   re-merged only when its pruned inputs change, the model stages are reused when the test case, scans and
   stage code are unchanged (`--fresh` forces a new answer). Control: `--start-at` / `--stop-after`,
   `--run dry|live|none`, `--headed` / `--headless` (default: env `QE_BROWSER`, else headless), `--run-timeout S` (default 900; result TIMEOUT), `--parallel N`. The model stages run one at a time. Diagnosis per step ("fix
   in test case", "fix in scans / pipeline", evidence, suggestion), a log per stage, `run_report.json` per test,
   `run_summary.json` per batch. Exit codes: 0 all passed, 2 a test failed, 1 a pipeline stage failed (CI-ready).

**What tests built from crawls prove:** how the application behaves today. They catch regressions; they cannot
judge whether today's behaviour is correct - that needs reference tests, user stories or human approval, which is
why the expected-result source is recorded on every check. Order: crawler and test generation first; script
generation and execution afterwards, as separate phases.

### 0.2 Test case input format

Full guide: `agent/TEST_CASE_GUIDE.md` (read it before writing or judging a test case). Summary:

```json
{
    "name": "Change Region From One Country To Another",
    "objective": "What the test proves, in one sentence (read by people, not by the model).",
    "steps": [
        { "step": 1, "action": "Open",   "description": "Open the application.", "page": "Home" },
        { "step": 2, "action": "Verify", "description": "Verify that the currency is \"EUR\".", "page": "Home" }
    ],
    "expected_results": [ "Step 2: the currency is EUR." ]
}
```

- **Location:** `agent/input/test_cases/<test>/test_case.json`. **Fields:** `name` (Robot test name),
  `objective` (documentation; the URL if it contains one), `steps[].step` / `action` / `description` (required),
  `steps[].page` (picks the scans / page file), `expected_results` and `steps[].expected` (each becomes a check
  after its step), `steps[].data` (the step's value kept apart from its text), `steps[].element` (bind a step to an
  element; the orchestrator writes it into a copy for crawl runs), `identity` (the signed-in user the test runs as).
- **Actions (17, any case; `agent/src/action_catalog.json`):** Open, Go back, Reload, Click, Enter, Clear, Press,
  Check, Uncheck, Select, Hover, Focus, Scroll, Upload, Wait, Verify, Read (a value from the screen into
  `${READ_<what>}`; guide section 4.3). Drag is not supported (the step becomes a failing keyword). `Check` is a checkbox unless the description starts "check that / whether / if".
- **Rules for a step:** one action on one element; name the element as on screen plus its kind (button, link,
  field, dropdown, option, menu, popup ...); one quoted thing per step (Click / Wait / Hover: the element's exact
  label; Enter / Upload / Press: the data; Select / Verify: the value); data exactly as on screen; steps doing the
  same to the same element are worded the same except the value; a Verify / Wait must be more than verb + element
  ("Verify that the 'Join our family!' popup is displayed", not "Verify Join our family popup"); end with a Verify.
- **Verify has three kinds:** a *value* (`Verify that the currency is "EUR"` -> `Get Text ... contains`), a
  *visibility* (`... is displayed`, no quotes -> `Wait For Elements State ... visible`), and *page text* (a value
  with no element found -> text visible anywhere on the page).
- **Steps about the page itself** ("Wait for the Checkout page to load", "Verify the page title is ...", "Verify
  that the URL contains ...") become `Wait For Load State`, `Get Title`, `Get Url` checks on the recorded page.
- **Expected results** are never reworded: placed after a step by its own `expected`, a "Step n:" prefix, or shared
  words (otherwise after the last step before the next placed result, as a soft check). Added checks are numbered
  "7.1" and named by code.
- **Icon buttons** are named by their accessible name ("Close"); **an element by its place** with in / next to /
  below ... (the words before the phrase match the element, the words after match its surroundings).
- **Test data** (products, sizes, colours): marked `||value||` or named with a kind ("the size "1 K""); a data
  value need not be crawled - another item of the same kind stands in and the keyword takes the value as an
  argument. A label (fixed on-screen text) must be in the crawl. Decisions and reasons: `data_review.json`;
  override with `data_decisions.json` next to the test case; kinds in `agent/src/test_data.json`.
- **When a step fails**, the diagnosis says where to fix it: test case (wording), scan (a page state not recorded)
  or pipeline (the model, an unsupported action). The guide's section 7 maps every cause to its fix.
- Test cases are the user's input: advice may be given, the files are never edited (section 3).

### 0.3 Product vision (the user's, 2026-10-04)

Phases the user named: 1 script generator, 2 orchestrator, 3 crawler + scanner, 4 test case / functionality
identifier. Future requirements (the first part is now built as the crawler; the rest is not):
1. **Record / crawl agent:** open the website, find the navigation points, navigate the whole application, scan the
   different states of each page, save them per page.
2. **Page methods instead of spec files:** page methods per page (about 5 scan files per page); outputs are page
   files; the stitcher that assembles end-to-end tests from page methods **stays manual** for now.
3. **Test case generation agent** (same or separate agent, in parallel): lists the functionalities possible on each
   page and writes each as an individual test case.
4. **Loop:** record agent -> test case / step generation -> prune -> merge as required -> capability file ->
   locator agent -> robot generator -> robot executor -> next page -> back to the record agent.

Assessment given to the user:
- The crawler is feasible when **code** drives navigation (Playwright, ARIA openers, DOM fingerprints for state
  identity, URL / DOM template sampling, recorded transitions as a state graph) and the 3B model only names, ranks
  or flags with constrained choices. Needs: crawl limits, a safety deny-list (no purchase / delete / logout, stay on
  the domain, staging only), supplied data for forms and login, geo / cookie overlays handled, a recrawl / diff
  strategy. The state graph gives exact pre-actions, exact scan selection and grounded page methods.
- Generated tests are **characterization tests** from the state graph: observed transitions give deterministic
  expected results, the model only phrases steps, and application bugs would become "expected". With no
  requirement oracle, correctness needs requirements or human approval. Levers: code-built skeletons with the
  model phrasing, schema-constrained elements / actions / values, validation plus run-as-check, rule-based
  selection, requirements as reference, a gold set with metrics, 7B-14B models only for judgement stages.
- Crawl and test execution should be **separate phases, not one loop**. Parallel model calls conflict with the
  Ollama determinism fix; failure triage is needed.
- Fine-tuning (LoRA, e.g. on Colab) only if retrieval plus patterns plateau, and only with company data approval:
  the application changes by region (the benchmark dev site shows a country popup and local currency by visitor country).

### 0.4 The original brief (`docs/archive/agentic_QE.md`)

The first task given to a coding agent, kept as the shortest statement of the architecture and working method.
Its task: improve `robot_generator.py` (then `agent/robot_generator.py`; code now lives in `agent/src/`). Inputs
named: Robot Framework + Browser library (not SeleniumLibrary), Ollama with `qwen2.5-coder:3b`, the recorder's
DOM / element JSON, a hand-written `test_case.json`, `capability_plan.json` (from `local_Agent.py`),
`1.scan.json` / `2.scan.json` (from the recorder), pruned scans (from `dom_pruner.py`) and locator plans (from
`locator_agent.py`). Goal flow: test case -> Qwen 3B -> capability; recorder -> scan -> prune; capability plan +
pruned locators -> locator plan -> generated Robot. Status then: everything up to the locator plan worked,
generation did not.

The working method it demanded (a good template for any task here): inspect the repository; read the file
completely; inspect the related code and the actual JSON files; run the current generator; inspect the actual
output; find root causes; do **not** rewrite the architecture; propose the smallest set of changes; implement
after approval or enough evidence; rerun; add regression tests for each bug found. Constraints: **no hardcoded
strings** such as "Save & Continue" -> a selector (work generically from test-case semantics and DOM evidence);
**too little evidence is a valid `NO_MATCH`**. The final report lists: files changed, root causes, fixes, tests
added, generator output, remaining evidence gaps, remaining limitations. The benchmark was the benchmark region-
country test.

---

## 1. What this project is

The project turns plain-English test cases into runnable Robot Framework tests for a web
application, without hand-written locators. It runs on one laptop, with a small local model
(Ollama, CPU) only where judgement is needed.

```
crawler (code, no model)            ->  states, transitions and scans of every page
  crawl_scans.py (code)             ->  per test: the route through the crawl, the scans in step order
  test_data.py (code)               ->  which quoted values are test data, which are labels
pipeline (orchestrator.py stages):
  prune -> merge -> expand -> plan -> locate -> pages -> generate -> publish -> run
```

| Stage | File | Model? | What it does |
|---|---|---|---|
| crawl | `agent/src/crawler.py` | no | Playwright crawler: scans pages, clicks/types/selects one action at a time, records state transitions; site mode discovers pages |
| route | `agent/src/crawl_scans.py` | no | follows a test's steps through the crawl's state graph; picks the scans and binds elements |
| data | `agent/src/test_data.py` + `test_data.json` | no | data vs label for each quoted value (`\|\|marker\|\|`, data kinds, crawl evidence, corrections) |
| prune | `agent/src/dom_pruner.py` | no | shrinks each scan to the useful elements (cached by hash) |
| merge | `agent/src/scan_merger.py` | no | merges the test's scans into one element list with per-scan occurrences |
| expand | `agent/src/expected_results.py` | no | turns expected results into check steps |
| plan | `agent/src/local_Agent.py` | **yes** | maps each step to a reusable keyword (capability) name and arguments |
| locate | `agent/src/locator_agent.py` | **yes** | picks the element for each step; evidence gate + page-state timeline checks the model's pick |
| pages / generate | `agent/src/robot_generator.py` | no | keywords per page, the `.robot` suite, selector templates for data |
| publish | `agent/src/page_publisher.py` | no | `agent/output/` - `pages/*.resource`, `tests/*.robot`, `data/*.json`, `common.resource` |
| run | Robot Framework + Browser library | no | runs the suite (`--run none` skips it) |

Model: `qwen2.5-coder:3b` through Ollama (`http://localhost:11434`), `num_ctx 8192`, unloaded around
calls for reproducible answers. Embeddings (reference reader only): `nomic-embed-text`.

Application under test so far: **the benchmark dev site** (`https://dev.example.com/`). Shows a country
popup and local currency by visitor country; config `agent/crawl_configs/<app>.json`.

Key ideas that make a 3B model workable: the model only names or chooses; code decides values (from the
step text), pages and components (from scans) and the names of added checks. Every failed step gets a
diagnosis `{fix_in: test case | scan | pipeline, cause, evidence, suggestion}`. Plan and locate are reused
when their inputs and code hashes are unchanged (`built_from`; `--fresh` rebuilds).

### Test case generator, data side (`agent/reference/reader/`, git-ignored)

The user's Excel test cases (~4,500, many applications) are **reference material** for a future
test-case generator, not tests to run. Built so far (code, plus local models only where noted):

| File | What it does |
|---|---|
| `reference_reader.py` | xlsx/xlsm/csv -> `tests.jsonl` + `reader_report.json`: header row by column names, one-row-per-step and numbered-cell layouts, Zephyr Scale export columns, exact + near duplicates (opposite tests never duplicates), quality flags, each test's page segments |
| `reference_index.py` | search: BM25 + `nomic-embed-text` embeddings fused by RRF; text queries; page queries per scan section (uncovered sections listed), restricted by the page filter |
| `reference_pages.py` | page filter: splits each test into page segments from its own words; finds a scan's page by name (title / URL / label) or by content (profiles learned from the tests' steps; header, menus and footer ignored). No application's page names in code |
| `reference_apps.py` | the application list. **`agent/reference/applications.json` is the user's config** (`{"applications": {"<name>": {"keywords": [...]}}}`; any keyword selects the application; created empty if missing, never overwritten). `draft` writes **`applications.summary.md`** for the user to read: the model's suggested applications (with a copy-ready JSON block), then every candidate by kind - sites and pages (settled by code), names the model did not call applications, names it did not answer. Names already in the config are left out. `check` shows what the config matches (tests per application and keyword, end-to-end tests, keyword clashes). The user moves the real applications from the summary into the config |
| `constructor_agent.py` | **constructor agent (first version, 2026-10-08)**: new test cases for one crawled page from the reference tests matching it. Code proposes (matching tests, the page elements each test's words point to, max 40, with ids), the model chooses per reference step (use / skip other page / not on this page / not needed; action word; element id; value - JSON schema, nothing else), code checks and writes (step text from the guide's templates, `element` binding = scan key, the element must take the action - no click on headings, values only from the reference step or the page, logins -> `<EMAIL>` / `<PASSWORD>`, each Verify's `expected_source` observed / reference, no check -> not written). Output: `agent/generated/constructed/<page>/<reference id>/test_case.json` + `constructor_report.json` (every decision, warnings) |
| `test_reference.py` | 35 offline tests: `cd agent\reference\reader; ..\..\..\.venv\Scripts\python.exe -m unittest test_reference` |

Data: `agent/reference/workbooks/full/Test Cases - eComm.xlsx` -> `agent/reference/index/full/`
(tests, embeddings, page query results in `pages/`). The Test Data column holds **real logins and
passwords** - keep this folder out of git and out of any non-approved environment.

---

## 2. Moving the project

**There is no git remote.** The repository is local (OneDrive folder). Copy the whole folder, not a
clone, because several folders are git-ignored and are needed:

| Folder | In git? | Needed? |
|---|---|---|
| `agent/src`, `agent/tests`, `agent/crawl_configs`, `*.md` | yes | yes |
| `agent/input/test_cases/` (the user's test cases) | **no** (ignored since this week) | yes |
| `agent/input/pages/<app>/` (the latest full crawl, ~1,500 pages) | no | yes, or recrawl (~5 h) |
| `agent/reference/` (reference reader code + the user's workbook, index, application draft; D1-D3 below) | no | yes - the code exists only here; the data contains credentials, copy only to an approved environment |
| `agent/generated/`, `agent/output/` | no | no (rebuilt by the orchestrator); (`agent/output/crawl/` with the older `app_long` crawl was emptied by 2026-10-08; the page filter results in `agent/reference/index/full/pages/` were made from it) |
| `.venv/` | no | recreate |
| Claude memory of the old account (`C:\Users\<user>\.claude\projects\...\memory\*.md`) | no | its rules are in section 3 and lessons in section 8; put them in a `CLAUDE.md` in the new account |

Branches: work is on **`crawler-agent`**; `master` is kept fast-forwarded to it
(`git fetch -q . crawler-agent:master`). Tag `crawler-base` marks the base of the supervised crawler
build. Latest commit: `bcdae47`. A leftover `.git/worktrees/master_check` cannot be deleted
("Permission denied") - harmless; delete it by hand when nothing holds it. A second worktree,
`..\Enterprise Robot Framework - pipeline` (branch `pipeline-mvp`, `af362bd`), was used by the pipeline
session; it is fully merged into `master` and can be removed (`git worktree remove`).

Hardware note: the laptop has an RTX 500 Ada GPU (4 GB); on 2026-10-07 `ollama ps` showed
`qwen2.5-coder:3b` at 100% GPU. Per test: plan ~23-30 s, locate ~15 s, run ~32 s. Embedding the 3,682
unique reference tests took 6 minutes.

Environment: one install section, in `README.md` (Install). It replaces the older steps that were listed here.

Tests: `.venv\Scripts\python.exe -m unittest discover -s agent\tests -v`
(177 tests, ~27 minutes - the crawler tests drive a real browser against local fixture pages).
All passed at `bcdae47`. Reference reader and constructor: 35 more tests in `agent/reference/reader/test_reference.py`
(offline, < 1 s; passed 2026-10-08).

---

## 3. Rules for whoever continues (the user's standing instructions)

From `AGENTS.md` (do not edit it):
- Use the project venv only. Pytest is not installed; tests are `unittest`.
- No application-specific text, URLs or selectors in Python - they go in `agent/crawl_configs/*.json`.
- Never edit `AGENTS.md`, `.clinerules`, `opencode.json`, `agent/CRAWLER_TASK.md`,
  `agent/src/verify_crawler.py`, `agent/src/agent_runner.py`. If one is wrong, say so.
- Never edit `agent/src/page_scanner.py` or `agent/src/scan_page/` (copied from the recorder). Do not
  read or use the recorder project (`..\recorder`).
- `locator_agent.py`, `local_Agent.py`, `robot_generator.py`: edit only when the task says so
  (the user has authorised the changes made so far).
- Never weaken, skip or delete a test to make it pass. Never commit secrets.
- Stay on the current branch: never switch branches, push, reset or rebase.
- Read large scan JSON files with short Python samples, never whole.

From working with the user:
- **HARD RULE: never update, reword or rewrite the user's test cases** (not even scratch copies as a
  "fix"). Fix the pipeline so the steps work as written. Writing advice is fine; the user edits their own files.
- Do **not** commit `agent/crawl_configs/<app>.json`, `.gitignore`, the test cases, `Solution Overview.docx`
  Commit only the code you changed. (The user's local `HEADLESS:False` lines in `orchestrator.py` were replaced on
  2026-10-08 by `--headed` / `--headless` and the `QE_BROWSER` environment variable.)
- When the user says "just tell me" / "don't change", answer without changing anything.
- Do not run the orchestrator when the user says they will; do not block waiting on long crawls.
- Explain causes with evidence (logs, scans, a read-only probe of the live page) before proposing a fix;
  propose, then implement on a "go ahead". Fixes must be generic, never tuned to one test or site.
- Fix one issue at a time and test small first (one test, one batch of 20), then widen.
- Do not guess: when there is no evidence, record that (`NO_MATCH`, "unsorted", "page not found").

---

## 4. Current state

### Latest the benchmark app crawl (`agent/input/pages/<app>`, finished 2026-10-07 06:10)

Command: `crawler.py --config ..\crawl_configs\<app>.json --site --out ..\input\pages\<app> --workers 6 --max-hours 10`

| | |
|---|---|
| Time | 4.7 h (stopped by itself: every reachable page handled) |
| Pages crawled | 1,544: 38 complete, 31 with gaps (860 actions not tried), 1,475 scan-only (alike pages), 33 failed |
| Not crawled by design | 7,908 excluded (other locales, `exclude_url_patterns`), 4,392 over the per-template limit |
| Page types | 34 (largest: sale 492, kids 241) |
| Popups | read once on `home-popups` (15 states), closed on every other page |
| Summary files | `coverage.json` (what is captured / missing and why), `site.json`, `run_summary.json`, `crawl.log` |

Failures: 6 empty pages, 7 restore failures (a menu item visible only on hover, `#new-featured`),
5 links to 404s (site bugs: an unrendered `$url('Page-Sh...` template link, `dev.example.com/example.com`),
2 frozen pages.

### Test cases (`agent/input/test_cases/`)

| Test | Status |
|---|---|
| `change_region` | passed earlier; route changed after this week's page-ranking fix - recheck |
| `skip_change_region` | passed earlier - recheck |
| `Product_search` (13 steps: popup, currency, search "a product", product, size, Add to Bag) | steps 1-7 pass live. Step 8 (click the search field) should now pass (`Click As User` fix) but **not yet seen in a full run**. Steps 9-13 never executed yet |

The user removed "Click on Search" from `Product_search`; the locator fix for it (section 5) is untested live.

Earlier (2026-10-05, from recorder scans, before the crawl-based routing): the user's extended
`change_region` (steps 8-11: Women -> Category B -> Product C -> size 7) located 10 of 11
steps (user: "worked 90%"); those steps went to pages that had not been scanned then.

### Reference test cases (`agent/reference/index/full/`, read 2026-10-07)

| | |
|---|---|
| Source | `Test Cases - eComm.xlsx` (Zephyr Scale export, one sheet, 27,693 rows) |
| Tests / steps | 4,492 / 27,318 |
| Duplicates | 297 exact + 513 near -> **3,682 unique** (indexed and embedded) |
| Flags | no steps 423, no expected result 519, single step 337 |
| Main page per test | landing 626, pdp 374, checkout 257, bm 168, plp 152, my bag 92, cart 74 ...; **878 without a page** (362 have no steps; others are in other systems or never name a page) |
| Text queries | good ("change the region", "apply a promo code at checkout", "verify header and footer") |

Page filter checked on 5 scans (results in `agent/reference/index/full/pages/`):

| Scan | Page found | By | Tests searched |
|---|---|---|---|
| Home | landing | URL with no path | 627 of 3,682 |
| Cruiser (product) | pdp | content | 374 |
| Category A (category) | plp | content | 152 |
| Help Center | help center | title | 7 |
| Order Status | order status | title | 15 |

Application list (2026-10-08): `agent/reference/applications.summary.md` lists 259 candidate names (used in
5+ tests) not yet in the config: 76 sites / pages settled by code (reliable), the rest classified by the 3B
model, which is **unreliable** - BM became "Brand Management" in one run and "Braintree" in the next; Page
Designer, SVS and Narvar flip between runs. It is a reading aid; the user decides.
`agent/reference/applications.json` already holds 11 applications (Storefront, Business Manager, Service Cloud,
SAP, Warehouse, PayPal, Adyen, SVS, Narvar, Teamwork, AnnexCloud) written by a Claude session on 2026-10-08
00:32 from the system names suggested in this file - **not confirmed by the user** (e.g. "SFCC" and "Page
Designer" filed under Business Manager; its notes call the list "the user's list of systems"). On the 3,682
unique tests it matches: Storefront 1,750, Business Manager 1,356, SAP 212, Adyen 170, PayPal 134, Narvar 99,
SVS 91, Warehouse 72, Teamwork 35, AnnexCloud 28; 1,104 tests are in two or more applications; 1,166 in none
(the store sites AI / AUK / AEU are in no application yet).

---

## 5. What was fixed (most recent first)

### This week (2026-10-06/07)

| Problem seen | Cause | Fix | Where |
|---|---|---|---|
| "Click on Search" bound to a hidden close (x) icon, timed out 30 s | the locator kept an element that appears only after a page change no step makes | such an element gives way to a candidate already on the page; kept as before when there is none or when an opener is found | `locator_agent.py` (`reachable_scans`, `unexplained_changes`) |
| Click on the search field failed after "Save & Continue" | `Click As User` checked the cover once - saw the closing country dialog, then plain-clicked into the rotating placeholder | re-checks every 0.5 s up to 10 s while something unrelated covers the element | `robot_generator.py` (`COVER_CHECKS`), fixture `covered_later.html` |
| Plan failed on 14 steps: names shifted by one step | the 3B model loses step numbering on long lists | steps asked in batches of <= 6, each checked with the batches before; the model copies `step_text`, a shifted answer is moved to its step | `local_Agent.py` (`step_batches`, `realign_steps`) |
| Plan failed: "Type Into Search Field" for "Enter Keyword or Item No." | the model names by meaning, the checker needs the step's words | when an attempt fails only on names, those steps are named by code ("Type Keyword Item No"), logged as warnings | `local_Agent.py` (`name_by_code`, `step_name`) |
| Typing in the search box: "readonly in every recorded state" | the editable state was only in `home`, the test was routed through `home-popups` | the route moves to the state where the crawl opened a read-only/disabled element (another state, or another crawl of the same URL) | `crawl_scans.py` (`_opened_elsewhere`) |
| "Save & Continue" routed to a login-wall page | 15 crawl folders match the home URL, unranked | full pages before scan-only ones; pages crawled at the URL before pages that only redirected there | `crawl_scans.py` (`Graph.at`) |
| A long crawl spends its time on alike controls; no record of what was missed | - | openers first (depth-first into what they open), alike controls last; `coverage` in each report + `coverage.json`; a rerun continues pages with gaps (`site.fill_gaps`) | `crawler.py` |
| Popups closed before they were captured | - | the first page that closes a new popup is crawled again with it kept (`<page>-popups`); later pages only close it | `crawler.py` |
| Clicks into a field covered by its own placeholder | the placeholder intercepts the click | click at the control's spot when a neighbour inside its box covers it (crawler and generated `Click As User`) | `crawler.py`, `robot_generator.py` |
| Data values (a product never crawled) failed to locate | values treated as labels | `\|\|marker\|\|`, data kinds, crawl evidence, corrections; an item of the same kind stands in; selector templates with the value as an argument | `test_data.py`, `crawl_scans.py`, generator |
| A page whose scripts freeze the tab stopped the run | - | `PageFrozen` fails that page only (`limits.frozen_ms`) | `crawler.py` |
| Selectors with an apostrophe crashed | role selector parsing | role selectors with a name pattern go through `get_by_role` | `crawler.py` |

### Reference reader (2026-10-05/07, git-ignored `agent/reference/reader/`)

| Problem seen | Fix |
|---|---|
| Zephyr Scale export read as 0 steps | generic header rules: `Key` -> id; step / test data / expected-result columns; plain-text and BDD script columns used as steps when a test has no step rows |
| Bullet lines inside one step cell split into steps (27 -> 80) | in one-row-per-step sheets a cell is one step |
| Opposite tests marked near duplicates ("is displayed" / "is not displayed", 72 pairs) | a different number of negations is never a duplicate |
| Page query on Home matched Checkout / Order Details tests | page filter (`reference_pages.py`) |
| Page names from links to other documents ("pdp project"), "status" -> "statu", "Category \| Group" spelling "BM" | only navigation targets count; stemming fixed; initials need 3+ letters |
| "Login to the site", "proceed to check out" not seen as pages | a domain is the landing page; two words also tried joined ("checkout") |
| One 120-name model call never finished (15 min timeout) | batches of 20 with fixed categories; sites and pages settled by code first |
| Steps starting "Open X" / "Log in to X" missed as candidates | cue words case-insensitive |

### Pipeline (2026-10-05, commit `39b3474`, merged `07e77b0`)
Per-step plan failure report (`capability_plan.errors.json`); test values stripped from keyword names in
code (once, quoted form first); `PAGE_STATE` checks (`Wait For Load State`, `Get Title`, `Get Url`) for
steps naming a page; expected results as added check steps (order-placed ones soft); step `data` and
`element` fields; reuse by hashes; `--parallel` via pabot with a fresh results folder; Robot warnings
in the report. Bugs fixed: "Application is opened" read as a value, added checks shifting the model's
mapping, a check reusing another check's keyword with a different element, bound steps skipping
pre-actions, value removal removing every occurrence, pabot reading a stale `output.xml`.

### Earlier (2026-10-04/05, see `git log` and `agent/CRAWLER_IMPROVEMENTS.md`)
Crawler milestones M1-M5 (state identity, one action -> settle -> rescan -> transition, page loop, site
mode), long-run robustness (pacing, 429 handling, undo before replay, quick state checks, error snapshots,
run time limit, retry pass), sitemap seeding, flows (pages reached only through steps), page types and
scan-only alike pages, frames, sampling repeated controls; pipeline: page checks, expected results as
checks, keyword reuse, parallel runs, failure diagnosis, readonly/disabled handling, deterministic model use.

---

## 6. Pending items

### Next up (small, already analysed)
1. **Gap filling cannot finish pages that hit `max_states_per_page`** (10 of the 31): the state count
   includes the earlier pass's states. Give each pass its own state budget, like its time and per-state
   action budgets (`crawler.py`, `_continue_previous` / the `max_states_per_page` check).
2. **`coverage.json` `next_run` text is wrong**: it says pages not crawled will be crawled; excluded and
   over-template pages never are. Say what a rerun really does.
3. **Run `Product_search` end to end** and fix what steps 9-13 show. Expected risks:
   - step 11 (product): the example tile comes from a crawled category page, the run clicks a tile on the
     never-crawled search results page;
   - step 12 (size): was bound to a "Men" link while step 11 failed; should move to a product page now;
   - step 13 (Add to Bag): bound on another product page (`ac_polo_m_app-html`), generic but unverified.
4. Recheck `change_region` and `skip_change_region` after the route ranking change.

### Built 2026-10-08 (readme sections named in brackets)
- **Text pass** (crawler): short plain texts (prices, counts, messages) added to scans, marked as no state; the locator
  uses them only for Read / Verify / Wait. **Off the site:** nothing outside `allowed_domains` is crawled (the
  existing the benchmark app crawl has about 90 states on www.example.com / alt.example.com; a recrawl removes them).
- **Pages by page type** (`page_types.json` in the crawl output; the app's 62 types named, 21 by hand), identities in
  routes and generated suites, `--headed` / `--headless` / `QE_BROWSER`, `--run-timeout`, `PYTHONIOENCODING` for
  Robot ("Run options").
- **Framework output**: `framework_publisher.py` / `--framework <app>` writes `Apps/<app>/` (pages on the Web action
  layer, `.locators.json`, `Tests/generated`, `Data/*.xlsx`). Open: fallback locators (only primaries now).
- **`--overlap N`** batches.
- **`verify_crawler.py`** updated with the user's approval (2026-10-08): checks the newer outputs; protected list
  without the three pipeline modules tasks may change; `--credentials`.
- **Reference side**: `agent/reference/applications.json` (reviewed from the draft; 5 names "unsure");
  `index/full/pages_review.json` (99 results marked); `MIN_RELEVANT` stays 0.6 (the score does not separate right
  from wrong); new title rule `TITLE_PAGE_MIN_TESTS` (precision 68% -> 76%, recall 88%).

### Designed, not built: application index (`agent/STATE_INDEX_DESIGN.md`, 2026-10-07)
A crawl-time index of states, transitions and element text, behind an interface so the storage (files,
SQLite, graph or vector DB) can change later. Routes query it instead of re-parsing scans (Product_search
route: 48 s, 91% scan parsing). The locator gets per-step pools from the step's state, a graph timeline
and pre-actions from recorded edges. The planner gets pages and names from the state. Five phases;
embeddings only if the recall check shows exact search misses. **Do not build until the user says so.**

### Built 2026-10-07: signed-in pages and journeys (`agent/CRAWLER_IMPROVEMENTS.md` A1-A4, J1-J5; readme "Signed-in pages")
Identities with a saved session (`--sign-in`, `--identity`), credentials from a git-ignored JSON file
(`credentials_file`, `${secret:...}`, redacted from every output), and journeys in the crawl config
(`{"crawl": ...}` checkpoints, `expect`, `reset`, `stop`). Tested on local fixtures only.
Open: the benchmark app identities and journeys (needs the user's credentials file and the site's real
selectors from a crawl), J6 payment fields in cross-origin frames, P1 routes and generated suites
per identity, C2 type-based field values.

### Known gaps
- **The crawler does not type search terms**, so no search-results state exists. Option: per-app
  `search_terms` in the crawl config, typed into search fields as an action.
- 33 failed pages: about 10 are site bugs (404s); 7 are restores through a hover-only menu item (S3 below).
- Planner: the model's raw answers are not saved (only errors) - saving them makes model failures diagnosable.
  Names made by code are plain ("Type Keyword Item No").
- The hidden-look-alike rule only considers candidates left in the step's narrowed pool; if the right
  element was filtered out, the step becomes `NO_MATCH` (clear message) instead of a wrong click.
- Possible strict-mode clash where a page has two `input[name=q]` (desktop + mobile); only one is visible
  on desktop today.
- Lazy-loaded product grids (scroll and retry); a per-page watchdog for hung pages.

### Open crawler improvements (`agent/CRAWLER_IMPROVEMENTS.md`)
S3 hover the parent menu before a menu item; S4 stop replaying states that replay differently;
C2 type-based values for unknown fields; C4 flows without a redirect; C5 `ignore_selectors` in state ids;
O1 record network calls per action (parked); R1 auto-scaled workers; R2 fresh session on 403/429;
R3 `<app>.json` to be untracked by its owner (`git rm --cached`); R4 `verify_crawler.py` does not check
the new outputs - it is a supervision file, the user must approve changes.

### Test case generator (reference side), in order
5. **Application list review (the user's, in progress).** The user reads `agent/reference/applications.summary.md`
   and moves the real applications into `agent/reference/applications.json` (any keyword selects an application:
   "ecommerce", "SFCC", "<app>"); `reference_apps.py check` shows what the list matches, `draft` again drops
   what is already listed. First confirm or correct the 11 applications a Claude session pre-filled (section 4).
   Decide where the store sites (AI / AUK / AEU / AE / UK / US / CREW ...) belong, probably keywords of the
   storefront application.
6. **Split tests by application** (designed, not built): the reader tags each *step* with its application
   (a step naming one switches, later steps inherit, the title/folder is the default) and flags
   `end_to_end`; `--app <keyword>` restricts the index and page queries to that application's steps
   (re-embed ~6 min); report tests per application and steps matching none.
7. **Calibrated 2026-10-08** from 99 page-query results marked by Claude (`index/full/pages_review.json`, for the
   user to correct): the score does not separate right from wrong (precision 66-75% at every threshold), so
   `MIN_RELEVANT` stays 0.6; a title naming another frequent corpus page and not the scan's page leaves the test
   out (`TITLE_PAGE_MIN_TESTS` 50: precision 68% -> 76%, recall 88%). The content fit (0.15, 1.2x lead) chose the
   right page on all 5 scans and stays.
   Known limit: page-name synonyms stay separate ("my bag" / "cart" / "shopping cart", "MA" / "my account").
8. **Constructor agent (D4) - first version built 2026-10-08, results weak on product pages.** Live:
   - Help Center (latest crawl, 3 matched tests): 2 written, 1 rightly not applicable. Steps grounded (real
     elements, observed values); warnings: ends without a check, compound reference steps ("1. ... 2. ...")
     reduced to one action.
   - Product page `unbridled_roper_w_foo-html` (19 matched): 0 written - 2 tests over 12 steps (not handled),
     2 not applicable. Causes: only the page's first scan is read (15 states crawled; "Size & fit" is in
     another state), and the 3B model pattern-fills element ids in list order ("Size Charts" link ->
     "Skip to footer content"). The code gates stopped every wrong answer; they cannot make good ones.
   Next, in order: read all states of the page (every scan in the page folder); propose candidates per
   reference step (top ~5 by words) instead of per test, and let code bind a step when one candidate is
   clearly best; batch tests over 12 steps (as the planner does); then gap tests for uncovered sections
   from the crawler's transitions; then the checker and evaluation (D5). The constructor is the stage where a
   larger model (e.g. Claude) would help most - a decision for the user (data leaves the machine, cost).
9. Move the reader *code* into `agent/src/` (data stays git-ignored) when the user agrees.

### Waiting on the user
- A git remote URL. (The reference workbook was delivered and processed on 2026-10-07.)
- Decision on recrawl strategy (full recrawl vs gap-filling passes) once item 1 is fixed.
- Review of the application draft (item 5) and of the page query results (item 7).

---

## 7. Roadmap

Agreed design (2026-10-04): **crawler = code; test-case generator = reader/identifier (code) +
constructor agent (model) + checker (code).** The user's ~4,000 Excel test cases (mixed applications)
are reference material for generation, not tests to run.

| Phase | Item | Status |
|---|---|---|
| 1 | Script generator: prune, merge, plan, locate, generate | done |
| 2 | Orchestrator: stages, batch runs, reports, parallel runs | done |
| 3 | Crawler + scanner; tests run from crawl output (route, bindings, data) | done, hardening (section 6) |
| MVP | value out of names, page-level checks, state-graph scan selection, evidenced pre-actions | done |
| D1 | Reference intake + dedup (`agent/reference/reader/reference_reader.py`) | done on the real workbook (4,492 tests), git-ignored |
| D2 | Quality flags and labels on reference tests: flags, page segments, application list | flags + pages done; application list drafted, needs user review; split by application designed |
| D3 | Retrieval index: BM25 + `nomic-embed-text`, fused by RRF (`reference_index.py`) + page filter (`reference_pages.py`) | built and embedded; thresholds uncalibrated; application filter next |
| D4 | Generator: per page/state, match references, constructor agent writes tests, checker grounds them; every Verify records its source (observed / reference / story) | first version built (`constructor_agent.py`); weak on product pages - see section 6 item 8 |
| D5 | Evaluation: held-out set - lint, grounded, runs, coverage | not started |
| D6 | Fine-tuning (LoRA) only if retrieval + patterns plateau | not started |
| 4 | Test case / functionality identifier per page; user stories as an optional second source | design only |

Product vision (user): crawl the whole application -> per-page methods and per-page generated test
cases -> prune/merge -> capability file -> locator -> generator -> run, as separate phases (crawl and
test execution should not be one loop). Generated tests are new files; originals are never changed.

---

## 8. Lessons about the 3B model (do not relearn these)

- Keep the definitions list in the plan prompt; a mapping-only prompt put test values into names and
  lost keyword reuse. The discarded `purpose`/`validations` fields also help keep values out of names.
- Adding steps to the model's input shifts its whole mapping - added checks are named by code after the call.
- Long step lists shift numbering - batch them (now <= 6) and check by copied step text.
- The model names by meaning ("Search Field") - accept code-made names when only naming fails.
- Unload the model around calls: a cached prompt prefix changes answers even at temperature 0.
- Use the model only to choose among candidates the code proposes, with a code gate after it.
- One long list in one call (120 names to group) never finishes: the model keeps writing JSON. Use small
  batches, fixed answer categories (enum in the schema) and a length cap.
- It does not know enterprise systems (BM, SFSC, SVS, Narvar): its guesses change with the batch. Settle
  what the data can settle in code, and leave the rest to human review.

---

## 9. Everyday commands

```powershell
cd agent\src
# crawl (site mode, resumes the folder; a rerun continues pages with gaps)
..\..\.venv\Scripts\python.exe crawler.py --config ..\crawl_configs\<app>.json --site --out ..\input\pages\<app> --workers 6 --max-hours 10
# all tests from the crawl output (--run: dry = default, live = run in the browser, none = stop before running)
..\..\.venv\Scripts\python.exe orchestrator.py --tests-dir ..\input\test_cases --scans-dir ..\input\pages\<app> --run live
# one test, stop before running it
..\..\.venv\Scripts\python.exe orchestrator.py --test-case ..\input\test_cases\Product_search\product_search.json --scans-dir ..\input\pages\<app> --run none
# a test's route through the crawl (no model, prints scans and bindings)
..\..\.venv\Scripts\python.exe crawl_scans.py ..\input\pages\<app> ..\input\test_cases\Product_search\product_search.json
```

Reference test cases (from the repository root):

```powershell
$py = ".venv\Scripts\python.exe"
& $py agent\reference\reader\reference_reader.py agent\reference\workbooks\full --out agent\reference\index\full\tests.jsonl
& $py agent\reference\reader\reference_index.py build --tests agent\reference\index\full\tests.jsonl      # ~6 min, Ollama running
& $py agent\reference\reader\reference_index.py query --tests agent\reference\index\full\tests.jsonl --text "change the region"
& $py agent\reference\reader\reference_index.py query --tests agent\reference\index\full\tests.jsonl --scan <scan.json> --out <result.json>   # --no-page-filter
& $py agent\reference\reader\reference_pages.py --tests agent\reference\index\full\tests.jsonl --scan <scan.json>
& $py agent\reference\reader\reference_apps.py draft --tests agent\reference\index\full\tests.jsonl     # ~2 min -> applications.summary.md; --no-model lists candidates only
& $py agent\reference\reader\reference_apps.py check --tests agent\reference\index\full\tests.jsonl     # what applications.json matches
& $py agent\reference\reader\constructor_agent.py --tests agent\reference\index\full\tests.jsonl --scan agent\input\pages\<app>\help-center\scans\1.scan.json --max-tests 3   # -> agent\generated\constructed\<page>\
```

Per test, `agent/generated/<test>/` holds `run_report.json` (route, bindings, stages), `data_review.json`,
`capability_plan.json` (or `.errors.json`), `step_plan.json`, `logs/*.log` and `robot_results/`.
An orchestrator `run` stage marked OK only means Robot ran - read `logs/run.log` for PASS/FAIL.

---

Suggested first prompt for the new Claude session: *"Read HANDOVER.md, AGENTS.md and readme.md. Follow the rules in HANDOVER section 3 and the lessons in section 8. Then tell me the state of the pending items in section 6 before changing anything."*
