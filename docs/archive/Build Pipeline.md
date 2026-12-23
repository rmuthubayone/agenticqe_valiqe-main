Archived 2026-12-10: historical (the Robot-only pipeline of October); superseded by `skills/valiqe-test-code/SKILL.md` (how a test case becomes code in each framework) and `agent/TEST_CASE_GUIDE.md`.

# Build Pipeline

Oct 30, 2026 · @VigneshRhaja Sekar

A build turns one written test case into a running Robot Framework test. Step 0 crawls the application once; for each test, the orchestrator then runs steps 1 to 6 in order. Code decides first in every step; a local model or Claude is called only where code cannot decide. This document records how each step works in practice, reviewed step by step against the code and a real build.

Status: steps 1 and 2 reviewed and confirmed, and restructured since (data marking moved to step 1, element finding to step 2); steps 3 to 6 still to review.

The rest of the solution is described after the build steps: Application discovery (step 0 in detail), Run and repair, Self-heal and the VALIQE portal.

## The steps

Each step reads the one before it. A step can run several stages, each its own .py service with its own log, cache and restart point. Claude's checks (the supervisor) run after Identify pages, Plan steps, Find elements, Assign pages, Write code and a failed run, and are off unless turned on in the platform's Agent settings. Steps 3 to 6 are as built, still to be confirmed in review.

| Step | Stage (service) | What it does | Who decides |
| --- | --- | --- | --- |
| **0 Crawling** | Crawl (crawler.py) | Visits each page, tries its actions; records states and the actions between them | Code, from the crawl settings; a person adds or deletes pages |
|  | Scan (page\_scanner.py) | Records each state's elements and a screenshot | Code |
|  | Clean (dom\_pruner.py) | Keeps the elements a step can use | Code |
| **1 Enrich Test Cases** | Make concrete (concrete\_steps.py) | Rewrites abstract steps as concrete ones, in a copy | Code finds them; Claude rewrites; a person decides |
|  | Add checks (expected\_results.py) | Adds the expected results as Verify steps | Code |
|  | Mark data (test\_data.py) | Marks the values its rules decide as test data; stops at a typing step that gives no value | Code |
| **2 Identify pages and elements** | Identify pages (crawl\_scans.py) | Places each step on a crawled page and checks its element; settles open data; a gap is captured in the run | Code; local model, then Claude, for ties and unreachable pages; Claude check |
|  | Clean states (dom\_pruner.py) | Keeps the usable elements of each state on the route | Code |
|  | Element pool (scan\_merger.py) | Merges them; ties each step's element to its entry | Code |
| **3 Plan steps, elements and pages** | Plan steps (local\_Agent.py) | Names a keyword for each step | Local model; Claude check |
|  | Find elements (locator\_agent.py) | Links each step to its element | Code, then local model, then Claude; Claude check |
|  | Assign pages (local\_Agent.py) | Puts each keyword on its page | Code; Claude check |
| **4 Write code** | Generate (robot\_generator.py) | Writes the test and its page keywords | Code; Claude check |
| **5 Publish** | Publish (page\_publisher.py) | Writes the test, its data and the page resources | Code |
|  | Framework (framework\_publisher.py) | Writes them into the selected framework | Code |
| **6 Run test** | Run (Robot) | Runs the test: dry run, live, or not at all | Robot; Claude checks a failed run |
|  | Capture (run\_capture.py) | Captures the page where a step fails; rebuilds from step 2 | Code; models only for why it failed or what closes a popup |

## Orchestrator

The orchestrator (orchestrator.py) runs the steps in order for each test, keeps each stage's output, and decides what runs again. It calls the stages as separate services and never does their work itself.

- **Runs the stages in order.** Each stage reads the files the one before it wrote, in the test's output folder. A stage that fails stops the build and its report names the stage and the steps that blocked it.
- **Reuses what has not changed.** Each stage records what its output was made from: the test case, the data decisions and settings, the crawl, the earlier stages' outputs and its own code. While those are unchanged, the output is reused and no model is called; when one changes, the stage runs again and says why. Fresh ignores this and asks the models again.
- **Starts and stops at any step.** Start at and End at pick a step; a rebuild reads the saved outputs of the steps before it.
- **Supervises, when turned on.** After a checked stage, Claude reviews its output against the evidence. A fix to an earlier stage builds again from that stage, at most 2 fix rounds per build.
- **Loops on gaps, with discovery rounds.** When a run fails at a page or element the crawl does not have, the page is captured where it failed and the test is built again from Identify pages, at most N rounds.
- **Builds many tests at once.** Tests build in parallel threads (Tests at once); stages that call a model run one test at a time.
- **Reports.** Each build writes a report per test (stages, timings, reasons for each rerun, warnings) and the Claude usage of the build.

## Step 1: Enrich Test Cases

Step 1 makes the test buildable, adds its expected results as checks and marks the test data its rules decide. Code does the work; Claude is called only when a step is too abstract to build. Reviewed and confirmed.

**Input:** the test case as written: its steps and its expected results.

**What happens, in order:**

1. **Find abstract steps (code, no model).** A step is abstract when it has no action word, does two actions ("and", "then"), opens several places at once, or acts without naming a control. The action words and vague words are lists in action\_catalog.json.
2. **Make them concrete (Claude, only if step 1 found any).** Claude proposes concrete steps into a copy, test\_case.concrete.json. A proposal is used only if it passes every check with no question from Claude, or a person accepted it on the Make concrete page. Otherwise the build stops here, and the steps before that point are built as a partial test. Claude is called once per version of the steps; with no abstract step, no copy exists and no call is made.
3. **Add the expected results as checks (code, no model).** Each expected result is matched by its words to the step it follows and inserted after it as a Verify step, unless a step already checks it. Output: test\_case.checks.json.
4. **Mark the test data (code, no model).** Values the test data rules decide are marked as data: values marked in the step, and values of a known kind (an email, a number, a size). In a typing step, a quoted field label is not the value: the value is the quoted value, else the words before the label (Type \<value> in the "\<Field>" field). A typing step that only describes its value (Type the email in the "Email" field) stops the build there as needing data; the steps before it are built as a partial test. A quoted value the rules leave open is treated as fixed text until step 2 settles it. Output: test\_case.expanded.json, which the later steps read.

**What it never does:** change the test case file; decide a value the rules leave open (the crawl does, in step 2); run a Claude check of its own output.

**Points to watch:**

- **A wait counted as the check.** An expected result is skipped when a step waits for the same thing. That holds only if the wait fails when the thing never shows; to confirm at step 4.
- **Read, then Verify.** A step that reads a value and states it, followed by an added check of the same value, gives two keywords for one check. Harmless.
- **Placement by words.** An expected result worded unlike every step falls back to placement by position, which is weaker.
- **No check of this step.** A badly placed check shows up only later, as a wrong element or a failed run.

## Step 2: Identify pages and elements

Step 2 places each step on a crawled page and finds its element, by code first; a model is called only for a tie or for a page the test cannot reach, and a step no page shows becomes a gap that the run fixes live. Reviewed and confirmed. Needs two settings on: Pages for gaps (models), and Discovery rounds on every run.

**What happens, in order:**

1. **Settle the data the rules left open** (code). A quoted value the crawl shows as one item of a list (similar items, not a menu or a heading) becomes test data; a single button or a menu link stays fixed text. A data value is tied to the crawl's example of its kind, which stands for it until run time: an element showing the value, or an item of its kind, never a link the route takes toward its page. Step 3 reads these marks, so it maps keywords once.
2. **Find the page and an approximate element (code).** Code searches outward from where the test is: the crawl's own action from this state, this state, states reachable from it, another crawl of the same URL, pages linked from here. The nearest level with a match wins. The element is checked at once by Find elements' own check (code: the right kind for the action, the step's words or the data's example, not removed by the cleaning). One that fails gives way to the next element of the same state, then the next state, up to 4 tries; if none passes, the step keeps its page and Find elements searches it in step 3.
3. **One page found:** the best case. The step is placed and the route goes on from it.
4. **Several pages tie** (linked pages at different URLs showing the step equally well): the local model picks the right one; if it cannot, Claude does. If neither can, the page code ranked first is used. The same URL crawled twice is not a tie.
5. **The element is only on pages the test cannot reach:** the local model, then Claude, pick one of them. Only pages that show the step's element are offered.
6. **Unable to match the step to any of the pages:** mark it as a gap and continue with the remaining steps. During the run:
   - The script fails at this step after going through the steps before it.
   - The page is captured where it failed, joins the crawl, and the build is redone from Identify pages: the step is placed on the captured page by code and its element found again. The whole test then runs again.
7. **If it fails again,** Claude's run check has one last round; then the test is marked as needing manual intervention.
8. **Claude's supervision** can remove a wrongly suggested element or a wrongly placed page. It never places a step itself.
9. **Clean the states (code).** Each page state is cleaned to the elements a step can use. The crawler cleans each state as it saves it; the build reuses that file while the scan and the cleaning code are unchanged, else cleans it again.
10. **Build the element pool (code).** The cleaned states on the test's route are merged into one pool, and each step's element is tied to its pool entry for step 3.

**Not used for now:** the user type a test runs as (only for crawls made under several logins).

**Model calls for one test case:**

| When | Who | How many |
| --- | --- | --- |
| A tie (build) | Local model, then Claude if it fails | One decision per tied step |
| Pages the test cannot reach (build) | Local model, then Claude if it fails | One decision per such step |
| Gaps at run time (discovery) | Code first; models only when code cannot tell why a step failed or what closes a covering popup | Per round, plus one Claude run check if a round brings no progress |

Each build-time decision is its own call, because each step's page depends on the one before. A step placed on a captured page needs no model.

**Known gaps:**

- **A wrongly identified previous step.** If an earlier step acted on the wrong element or page and passed, the next step's failure cannot be traced by the platform: the capture shows the wrong page. Needs manual intervention.
- **A disabled element.** If the element is disabled when the test reaches it (an earlier step missed something, wrong data, the application, flakiness, or a disabled copy picked), the platform cannot resolve it. Needs manual intervention. Today the loop does not recognise it and uses its discovery rounds before stopping.

## Step 3: Plan steps, elements and pages

Step 3 turns each placed step into a keyword with an element and a page: it names the keyword, links the step to its element, then groups the keywords by page. Reviewed against the code and a 23-step build: the design holds; the six findings below are fixed in code except the crawl gap, and a full rebuild is still to confirm them.

**Input:** the steps from step 1 with the data step 2 settled, the element pool from step 2 (merged\_elements.json), and the page each step was placed on.

**What happens, in order:**

1. **Plan steps** (local\_Agent.py → capability\_plan.json).
   - Code first reads each step's facts: its action, the typed or checked value, and the target words.
   - The local model names one keyword per step, from the step's own words only; it never sees the objective, the expected results or the pages. Steps go 6 at a time; each batch sees the names already given, so a step doing the same thing reuses one.
   - Code checks every answer: the step's action kept, no test value in the name, the name naming what the step acts on, steps sharing a keyword sharing a target. A rejected batch is asked again, up to 3 tries; the last try goes to Claude.
   - If every try fails only on names, code names those steps itself ("Type \<Field>") and warns.
   - Added checks from step 1 are named by code, reusing a keyword of the same check.
2. **Find elements** (locator\_agent.py → step\_plan.json).
   - Steps with no element (Open, waits on the page) are marked as not needing one; a step about the page itself (its title, address or a named page) becomes a page check.
   - A step whose element step 2 already found and checked is accepted by code, unless another candidate shows more of the step's words. No model call.
   - Otherwise code narrows the pool to elements passing the evidence check (the right kind for the action, showing the value, naming the target) and to page states on or after the previous step's. If one element clearly shows only the step's words, code picks it.
   - Else the local model picks among the candidates, in rounds while the pool is large; its pick must pass the same check and the timeline, or it is dropped and the model asked again.
   - No accepted element: Claude decides among the same checked candidates. Still none: the step is NO\_MATCH, with a diagnosis (fix in the test case or in the scan) and the model's closest guess kept for review, never used.
   - For each element, code also finds the click that reveals it (a menu or tab opened first), from the crawl's recorded actions, else the model.
3. **Assign pages** (local\_Agent.py, the same plan file).
   - Each keyword goes to the page of the first step that uses it, renamed to its page type (all product pages are one page). Its component is the part of the page it sits in: a labelled section, or a dialog's, form's or content section's heading; a navigation menu, header, footer, search or sidebar is named by what it is (Navigation, Header, Footer, Search, Sidebar), since a heading inside a menu names only one column of it; else a container with a stable id; else the page itself.
   - An Open step goes to the first recorded page. A step that was not located takes the page the crawl route ran it on; with no route page either, it goes to the catch-all page Application, never to the page an earlier build left in the reused plan file.

**What it never does:** change the test case or its data; place a step on a page (step 2 does); use an element the evidence check rejected; split one keyword across two pages (it stays on its first page, with a warning).

**Model calls for one test case:**

| Stage | Who | How many |
| --- | --- | --- |
| Plan steps | Local model, Claude on the last try | 1 call per batch of 6 steps, up to 3 tries a batch |
| Find elements | Local model; Claude when no element is accepted | Several per step: filter rounds, the pick, retries after a rejected pick |
| Assign pages | None | Code only |

In the build reviewed: 4 keyword batches, two of them reaching Claude, and 96 element calls taking 180 s. Every stage is reused while its inputs are unchanged, so a rebuild usually calls no model here.

**Findings and fixes:**

| Finding | Fix | Status |
| --- | --- | --- |
| A quoted field label was read as the typed value (`Type <value> in the "<Field>" field`): correct keyword names were rejected, steps were named with test data in them, and Find elements searched for the value (5 of 23 steps) | A quoted phrase followed by a field word, or after in / into / to / on, is the field's label and the target; the value is the quoted value, else the words before the label (action\_catalog.json `typed_values`; locator\_agent.py). Step 1's data marking reads values the same way | Fixed |
| A typing step that gives no value ("Type the email in the Email field") searched the page and reported "fix in the test case" | Step 1 stops the build at that step as needing data; the steps before it are built as a partial test, and discovery does not capture for it | Fixed |
| Another field sharing words with the label passed the check (a card-number field for a gift-card number) | A typing step's quoted field label must be on its field: name, placeholder or the text beside it | Fixed |
| A click accepted an element whose id, not its text, held the quoted label (a card field for "Checkout") | A quoted label a click names must be on the element's text, name, title or placeholder | Fixed |
| A data value took a navigation link as its example (a size tied to a menu link the route took toward the product page) | Only an element showing the value, or an item of its kind, is a data value's example (step 2) | Fixed |
| Keywords not located kept a page name an earlier build left in the reused plan file; menu links took a menu column's heading as their component | Not-located keywords go to Application; landmarks are named by role | Fixed |
| A field read-only in every crawled state (it becomes typeable after a click) | A crawl gap: the state after that click was not recorded. Find elements is right to refuse it; a discovery run captures it | Not a code fix |

Proposed, not built: give Plan steps the existing keywords of the pages a test visits, so it reuses a framework keyword by name where the step does the same thing. Publish would still match by what the keyword does.

**Points to watch:**

- The evidence check is the gate for every element. With the fixes, a quoted label must be on the element itself for clicks and typing; other wrong picks are still caught only by Claude's check, which is off unless turned on.
- Keywords are named before elements are known, so a name cannot use the element's real label; and Find elements reads the keyword's arguments first, so a naming mistake becomes a search mistake.
- Steps named by code are flagged as warnings only.

## Step 4: Write code

Step 4 writes the Robot Framework test and its page keywords from the plan of step 3, by code; a model only names groups of form-filling steps, and Claude's check, when turned on, can correct the plan. Nothing the test case does not ask for is added. As built; still to confirm in review.

**Input:** the test case (the expanded copy from step 1), the keyword and step plans from step 3 (capability\_plan.json, step\_plan.json), the element pool (merged\_elements.json) and the saved task names (group\_names.json).

**Output, in generated/\<test>/:** the suite (\<suite>.robot), its test data as a variable file (\<suite>.json), and the same suite as data for step 5 (\<suite>.parts.json).

**What happens, in order:**

1. **Name the tasks** (keyword\_groups.py). Runs of form-filling steps are grouped into one task keyword. The local model names each new task; a name already given, by a model or a person, is kept and not asked again. Code checks every name (2 to 5 words, verb first, no test data) and names it itself, with a warning, when the answer fails.
2. **Group the steps by keyword** (robot\_generator.py). Test data is removed from keyword names. A click that reveals the element (a menu or tab opened first) goes inside the keyword when every step shares it, else before each call. A reveal that was not confirmed is written only as a comment for a person.
3. **Write each keyword's body.** Each action maps to a Browser keyword: clicks and checks use the framework's Click As User and Check As User; typing, choosing, key presses and uploads use Fill Text, Select Options By, Press Keys and Upload File By Selector.
4. **Write the checks.** A Verify becomes a wait for the element to be visible, or a text check that the element contains the expected value; a check of the page itself waits for the page and checks its title or address. A check added in step 1 is written only if its element was found with evidence; otherwise the test says, in a comment, that it is not checked.
5. **Write the locators.** Each selector becomes one variable. Only stable, unique selectors are used; selectors built from the page's structure are limited to the visible copy; up to 3 fallbacks are kept for later healing. A data item gets a template selector with the value as an argument. Values are escaped so Robot reads them as written.
6. **Write the test data.** Each value goes to the data file as a variable (one per step when steps share an argument). A value read from the page is stored and used by the later step that refers to it.
7. **Write what could not be built.** A step with no element found becomes a keyword that fails with the reason; the test carries comments with the diagnosis and the nearest candidates. It never passes silently.
8. **Soften two cases.** An added check placed by order only, and a step an earlier run's repair made optional (a popup that may not show), run as warnings on failure.
9. **Write the settings:** Browser library, the data file, opening and closing the browser, headless mode, browser channel and timeout. Shared helpers (Click As User waits for the element, retries while something covers it, closes known popups and waits for the page to settle) are written into the suite; step 5 moves them to the common resource.
10. **Check the locators** against the crawl: a warning when one is not unique on every crawled page of its type.

**Claude's check (when turned on):** Claude reviews the written code against the evidence for a wrong action, a wrong element's locator, a reveal on the wrong element, a repeated check, or a keyword on the wrong page. Its fixes (rename, choose another checked candidate, mark not found, drop a reveal, move a keyword) are checked by code, change the plan, and rebuild from the stage they touch, at most 2 rounds. It never writes a selector, changes the test case or marks a step passed. Skipped, with a warning, when Claude is unavailable.

**What it never does:** add a step or check the test case does not ask for; invent a locator; let a step with no element pass; change the test case.

**Model calls for one test case:**

| When | Who | How many |
| --- | --- | --- |
| Name a task | Local model (or Claude, if configured) | 1 per task not yet named |
| Claude's check | Claude | 1 per build when turned on; reused while the output is unchanged |
| Writing the code | None | Code only |

**Points to watch:**

- **The generator always runs again;** only task names and Claude's verdicts are reused.
- **Steps of one keyword on elements with no common selector** use the first one, with a note.
- **A data value with no template selector** becomes a failing line.
- **A reference to a value not read by an earlier step** is used as written.

## Step 5: Publish

Step 5 writes the built test, its data and its page keywords into the selected Robot framework, by code alone; it keeps every change people made there and never changes a keyword the framework already holds. As built; still to confirm in review.

**Input:** the test's parts from step 4 (generated/\<test>/\<suite>.parts.json) and agent/framework.json: the framework folder and where tests, page resources, test data and the common resource go.

**Output, in the framework:** the test (\<tests>/\<test>.robot), the page resources (\<pages>/\<Page>.resource), the test data (\<data>/\<test>.json, plus an .xlsx where the framework keeps one), and the publisher's own state in a .agent folder: what it published last, the generated text of each file, set-aside copies, names people changed.

**What happens, in order:**

1. **Only this test is written.** Its test and data files are written; other tests are merged in from their saved parts. A test never published, or one a person deleted, is left out (with a warning).
2. **Names people changed are kept.** Renamed variables (found by value) and keywords (found by body) keep their new names; data fields keep their published names; names the framework already uses for its own values are never given to generated locators.
3. **Page resources are rebuilt from all tests,** keeping everything already published unless a person deleted it.
   - One variable per selector; a name held by another value becomes \<NAME>\_2.
   - A keyword that does the same thing as an existing one (same steps, arguments by position, locators by value) reuses it.
   - The same name doing something else becomes "\<Name> 2", with a warning; a placeholder keyword never takes a working keyword's name.
4. **The test is written** in the framework's own pattern when its common resource provides one (initialise, get data, set data).
5. **People's edits are merged in.** Edits are found by comparing each file with the text last generated. Robot files merge by variable, keyword and test; other files by line. Imports a person added stay. An edit with nowhere to go, or a file the publisher has no record of, is copied to .replaced first.
6. **Strict check.** Every keyword a file already holds, published, hand-written or edited, must still do exactly the same; no file holding keywords may be removed. Otherwise nothing is written, one ERROR line names each keyword, and the publish fails. The only exception: a placeholder keyword that only failed may get a working body.
7. **Test data is merged.** Rows sit in a Data sheet (JSON, mirrored to Excel). Empty cells and cells still holding the old generated value take the new value; a new field becomes a new column; a person's values are kept; nothing is removed.
8. **Files no test writes any more** are removed, except those holding keywords and other tests' files; an edited one is set aside first.
9. **Write and check.** The files and the publisher's state are written, then a check of the published test (a missing keyword, an undefined variable) fails the publish on errors.

**What it never does:** overwrite people's edits (unless a person runs it with discard edits, and then only for the built test's own files and the keywords only it uses); change, rename or remove an existing keyword; remove data rows, columns or a person's values; write the framework's common resource; change another test's test or data files.

**Model calls:** none.

**Points to watch:**

- **Page resources are still rebuilt from every test's parts,** though only the built test's own files are written.
- **The Excel data file is written before the strict check,** so a publish that fails can still leave it updated.
- **The optional per-application publisher** (framework\_publisher.py, Apps/\<app>/) still republishes all tests, does not keep hand edits and removes files without the strict check.
- **A locked workbook** (open in Excel) gives only a note, not a failure.
- **No dry run:** the strict check is the only guard before writing.

## Step 6: Run test

Step 6 runs the published test with Robot Framework and, with discovery rounds on, repairs or rebuilds it from the page where it failed until it passes or a person is needed. The run itself calls no model. As built; still to confirm in review.

**Input:** the published test file and its data from step 5, and the run settings: mode, discovery rounds, headless or visible browser.

**Output:** Robot's output, log and report in generated/\<test>/robot\_results/ (the previous output is deleted first, so an old result is never read as new); run\_report.json per test, with each step's result (pass, fail, warning, not run, not built), the first failure, its category, model and Claude usage, and the discovery rounds; run\_summary.json for a batch. Exit code 0 when all pass, 2 when a test fails or times out, 1 on a pipeline error.

**Run modes:**

| Mode | What it does | Default |
| --- | --- | --- |
| Dry run | Robot checks the test without opening a browser | Command line |
| Live | Runs the test in a browser, headless unless asked | Platform |
| None | No run |  |

**What happens, in order:**

1. **Check before any browser opens.** A missing keyword or an undefined variable in the published test fails the step at once.
2. **Run.** Robot runs the test (900 s timeout per test). A live run carries the capture listener.
3. **Capture where it failed.** When the first step of the test body fails, the listener scans the page once, before the browser closes: elements, a full-page screenshot, the address, the failing keyword and any covering popup. Nothing is clicked or typed. A passing partial build is captured at its end.
4. **Find the failing step** from Robot's output, mapped back to the test's step.
5. **Decide the round** (only with discovery rounds on). The failure is classified by code rules first, then the local model, then Claude. The rounds stop on a pass, an application, data or step failure, a build error, an earlier step failing than before, the same failure twice, no capture, or a step that does an action configured never to repeat (placing an order).
6. **Repair or rebuild.** The captured page joins the crawl, and the test is built again from the stage the repair needs: a relocated element from Assign pages; an optional popup step or a code fix from Write code; a gap, a covering popup or a partial build from Identify pages; a flaky failure simply runs again. Every round publishes and runs the whole test again.
7. **Claude's run check, once.** When the same step fails again for the same reason, Claude's check is turned on for one rebuild from Identify pages; its fixes are checked by code (at most 2 rounds). If the failure repeats, the rounds stop with "a person is needed".

**Batch runs:** tests build one after another (build stages may overlap; model stages, publishing and runs stay one at a time). With parallel runs, all published tests run together once at the end; discovery rounds need one test at a time and a live run.

**What it never does:** click or type while capturing; repair an application defect or missing data (both stop the rounds); change the test case; rewrite a step's code more than once.

**Model calls for one test case:**

| When | Who | How many |
| --- | --- | --- |
| The run | None | Robot only |
| Classify a failure | Code rules; local model, then Claude, only when no rule matches | At most 1 per round |
| Pick a popup's close control | Local model, then Claude, only when the crawl's rule finds none | At most 1 per round |
| Claude's run check | Claude | Once per discovery sequence |
| Rebuilt stages | As in steps 2 to 4 | Only for what changed |

**Points to watch:**

- **A live run acts on the real application.** The list of actions never to take stops later rounds after such a step ran; it does not stop the first run from doing it. Run against a test environment.
- **Only the first failing step is examined;** a wrong earlier step that passed is not detected.
- **A disabled element** has no handling of its own and uses up the rounds.
- **Discovery needs a crawl** to save captures into; without one it stops at once.
- **The browser channel is fixed at build time,** not chosen per run.
- **Parallel runs are never supervised by Claude.**

## Application discovery (step 0)

The crawler maps the application into pages, states and the actions between them, by code alone; no model is called. Every build places its steps on this map.

**Input:** the application's crawl configuration (crawl\_configs/\<app>.json): start address, allowed domains, actions never to take, limits, and the identities to sign in with.

**What happens, in order:**

1. **Open and settle each page.** Popups and overlays are closed on open; each popup is first saved once as its own page, so tests that need it can use it.
2. **Scan the state** (page\_scanner.py, the recorder's scan code): every visible control and heading, with its selectors and a screenshot. Fragile selectors get stable ones derived from the scan and checked on the live page.
3. **Try one action at a time** (click, open, select), let the page settle, and scan again. A changed page is a new state; the action between the two is recorded as a transition.
4. **Repeat within the limits:** states per page, actions per state, depth, minutes per page, pages per template, total pages and hours. Workers crawl pages in parallel.
5. **Reach deeper pages:** signed-in crawls use named identities whose secrets stay in a local file; journeys and recordings take the crawler step by step to pages links do not reach.
6. **Save** each page with its states, transitions, cleaned scans and a coverage report. A later crawl continues where this one stopped; Scan one page adds or refreshes a single page, keeping the earlier one as history.

**What it never does:** leave the allowed domains; take a denied action (buy, delete, sign out and the like, listed in configuration); bypass bot protection; call a model.

**Other ways in:**

- **Recorder:** a person records a flow the crawler cannot do (one-time codes, payments); the recording becomes page scans and, if wanted, a test case.
- **Scan one page:** one address scanned on demand, into the same map.
- **Run capture:** a page a test reached but the crawl missed is captured during the run and joins the map (Run and repair, below).

**Points to watch:**

- **Depth and time limits** leave states unexplored; the coverage report and Crawl completeness show where.
- **States that cannot be restored** (a replay that no longer reaches them) are given up after two tries.
- **Deep flows need valid data:** a checkout is mapped only as far as the data the crawl is given.
- **Pages are not yet linked into end-to-end flows** across the map; planned with impact analysis.

## Run and repair

Every failed build or run is given one of six categories, by code first; categories 1 and 5 are repaired automatically in discovery rounds, the others stop and go to the right person (run\_repair.py, run\_capture.py).

**Input:** the build's report (the stage and step it stopped at) or the run's failure message, and the page captured where the step failed.

| Category | What it means | What happens |
| --- | --- | --- |
| **1 Locator** | The step's page or element was not found, or the wrong one (a hidden copy, another state's) | Repaired: the element is looked for again on the captured page and the build continues from Assign pages |
| **2 Step** | The step cannot be read, is unclear or is missing | Stops; back to the test case's author with the reason |
| **3 Data** | The test data is missing or wrong ("any product", a card number the application rejects) | Stops; waits for valid data |
| **4 Application** | The application answered something other than what the test expects | Reported as a defect; never repaired |
| **5 Code** | The code written for the step: a missing keyword, variable or import, or an element that shows only sometimes | Repaired: written and published again once; a popup-closing step that did not show becomes optional |
| **6 Other** | The network, timing, the browser | Run again once, then reported |

**What happens, in order:**

1. **Run live** with capture on: when a step fails, the page it failed on is scanned and saved into the crawl.
2. **Classify** by code from the report and the message. In a discovery round, rules decide first, then the local model, then Claude.
3. **Repair category 1 (relocate).** The captured page is cleaned and merged after the build's own scans; its elements pass Find elements' evidence check and are ranked by the step's words. The closest is taken by code, else the locator's model picks. The same element the run failed on, or none, is no repair.
4. **Repair category 5.** A missing keyword, variable or import is written and published again, once. A step that closes a popup the captured page does not show runs only when it shows; this is kept and applied again by later builds while the step's text is the same.
5. **Run again,** up to the number of discovery rounds set. Every repair is listed in run\_repairs.json with its round and why.

**What it never does:** repair an application defect (4); guess missing data (3); rewrite a test case (2); repeat a repair that did not change the element.

**Points to watch:**

- **A wrong earlier step that passed** makes a later step fail on the wrong page; the capture shows that page, so the cause cannot be traced automatically.
- **A disabled element** at run time is not yet recognised and uses up the discovery rounds before stopping.

## Self-heal

Self-heal keeps any existing Robot Framework suite running when the UI changes: a listener added to the normal run command heals safe breaks during the run and proposes the permanent fix, which a person accepts. It is a separate package (selfheal), independent of the build; it learns only from the suite's own passing runs.

**Input:** the suite as it is, run with one listener option (`robot --listener selfheal.Listener ...`), and the baselines learned from earlier passing runs: for each step, its page, an element fingerprint and a screenshot.

**What happens, in order, when a step cannot find its element:**

1. **Wait once more** (a slow page is not a change).
2. **Find the same element by code:** the page is scanned and every element scored against the step's fingerprint; a clear best match is used.
3. **Ask a model only if code cannot decide:** the local model (off by default), then Claude (on by default); each switchable in selfheal.json.
4. **Heal and continue:** the step acts on the healed element, and the heal is reused wherever the same old value appears later in the run.
5. **A flow change** (the element is gone and the page is not the one the step passed on): with ask on, the run stops and a page opens for the person watching. They do the new steps in the test's browser, or answer "it is a bug" or "no longer needed". The answer is kept and replayed by later runs, CI included.
6. **Report:** each run writes a report of proposals, one per thing to change. Accept writes the fix into the script (with a backup, a dry run and Undo); Reject forgets it.

| Failure kind | What self-heal does |
| --- | --- |
| 1a Flow change | Asks a person (ask on); replays their answer; Accept adds the new steps as a keyword |
| 1b Locator change | Heals during the run; proposes the new locator |
| 1c Flaky, timing or environment | Waits and retries; reports |
| 1d Application bug | Reports; never heals |
| 1e Test data used up or expired | Reports; asks for data |

**What it never does:** change a script without Accept; heal on another page, inside a TRY or a tolerant keyword, or in an absence check; store or replay a typed password; wait for a person in CI (ask is off by default).

**Points to watch:**

- **Heals last for one run** until accepted; keeping them across runs is offered as a setting, not built.
- **Popups covering an element** are classified, not closed, unless a person showed how to close them.
- **Robot Framework with Browser only for now;** Playwright and Selenium adapters are planned.

## VALIQE portal

The portal is where people start every job above, see its results and approve its changes; it runs locally (run\_platform.py) and calls the same pipeline code. Menus marked Later are planned, not built.

| Menu group | What it is for | Main screens |
| --- | --- | --- |
| **Command Center** | The state of every application at a glance | Application portfolio, alerts, recent agent activity |
| **Application Discovery** | Step 0: map the application | Crawl jobs and configuration, application map, crawl completeness, element catalog, crawl health, recorder, scan one page, SAP automation |
| **Automation Build** | Steps 1 to 5: test cases to published scripts | Test cases, build jobs, automation assets, test data, locator health and self-healing, duplicate tests |
| **Automation Scenario Builder** | End-to-end scenarios from existing framework keywords | Keyword catalog, keyword usage, scenario editor, duplicate scenario checker |
| **Execution** | Step 6 and Run and repair | Run jobs, run results, failure triage, local readiness, framework runs, flakiness and quarantine |
| **Insights** | Quality of the application and of the solution | Application KPIs, intelligence feed, solution KPIs, execution telemetry and reports |
| **Administration** | Setup and control | Applications and environments, frameworks, users, agent configuration (each model and Claude check on or off), models, audit log, platform settings |
| **Business Process Intelligence** | Requirements to tests (Later) | Requirements intake and analysis, process mining, scenarios and coverage, test generation inbox |

**What it never does:** write into a framework without a person's action (Publish, Write the files, Accept).

**Points to watch:** change and impact analysis, change-based test selection and the flow explorer wait for the navigation graph (pages linked into flows), planned with impact analysis.

## Steps still to review

Each step gets its own section above as it is confirmed, in the same shape: input, what happens, what it never does, an example, points to watch.

- [x] Step 2: Identify pages and elements
- [ ] Step 3: Plan steps, elements and pages
- [ ] Step 4: Write code (confirm a wait fails when what it waits for never shows)
- [ ] Step 5: Publish (only the tests a new test affects, not all)
- [ ] Step 6: Run test, with discovery rounds
