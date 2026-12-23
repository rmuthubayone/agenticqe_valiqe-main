# Task: Agent 1 - State-Transition Crawler

Build `agent\src\crawler.py`: a semi-deterministic crawler that, for each page of an application:

1. scans the page when it arrives,
2. performs an action on the page,
3. when the action causes a state transition, rescans the page and records the transition,
4. returns to the earlier state and repeats with the next action, and also explores each new state it found,
5. stops when every action of every state of the page has been tried (or a limit is reached).

**Do not write a new scanner.** The page scan already exists in this repository: `agent\src\page_scanner.py`
(the recorder's scan code, copied into `agent\src\scan_page\`). The crawler's own new code is the exploration loop:
actions, transition detection, state bookkeeping, output files.

No language model is used by the crawler. Same input -> same output.

---

## 1. The page scanner (already built - use it, do not change it)

`agent\src\page_scanner.py` (read it fully, it is short) gives you:

| Function | What it does |
|---|---|
| `scan_page(page, app, page_name, build="crawler")` | Scans the current page of an open Playwright page and returns the scan dict in the recorder's `n.scan.json` format (`version`, `tool`, `meta`, `elements: [{key, element}]`). Verified: same structure as `agent\input\pages\ShipToIndia_popup\1.scan.json`, accepted by `dom_pruner.py`. |
| `mark_user_action(page)` | Call right before each crawler action: elements the action adds are then profiled as dynamic (`element.renderingType`) in the next scan. |
| `save_scan(scan, path)` | Writes the scan file. |

- Do not edit anything in `agent\src\scan_page\` (see `agent\src\scan_page\SOURCE.md`). If the scan seems wrong, report it
  instead of changing it.
- The recorder project itself is not used and must not be read or changed.
- Each scan takes a few seconds on a real page. Do not scan more often than the loop below needs.

### Comparing two scans (you build this, in Python)
Write `compare_scans(before, after)` in `agent\src\crawler.py`. Match elements one to one between the two scans, in
passes, taking a match only when it is unique on both sides:
1. same `role` + `accessibleName`,
2. same unique non-positional selector (a `selectors` entry with `unique: true` whose `kind` is not `css-path`,
   `xpath`, `anchored` or `anchored-low`),
3. same `key`.
Unmatched old = removed, unmatched new = added; matched with different `text`, `aria` states or `attributes`
(`aria-expanded`, `aria-selected`, `checked`, `value`, `class`) = changed. Ignore `rect`, `perf` and timing fields.

## 2. Other context to read first

| What | Where | How |
|---|---|---|
| Pipeline overview and stage registry | `agent\src\orchestrator.py` (docstring, `STAGES`) | Read the docstring, search for `STAGES` |
| Project goals and constraints | `docs\archive\agentic_QE.md` | Read fully (short) |
| A real recorder scan | `agent\input\pages\ShipToIndia_popup\1.scan.json` | Do NOT read the whole file. Print top-level keys, `meta`, and 2 entries of `elements` with a Python one-liner |
| Scan fields the pruner uses | `agent\src\dom_pruner.py` | Read in parts |
| A working end-to-end flow on the target app | `agent\generated\<benchmark test>\generated_test.robot` | Read fully: the flow, the locators, and the waits that were needed |

---

## 3. What to build

### Files
```
agent\src\crawler.py                          the crawler (CLI + functions)
agent\crawl_configs\<benchmark>.json      config for the benchmark app (all its specifics live here)
agent\tests\test_crawler.py               unittest tests, offline
agent\tests\fixtures\*.html               small local HTML pages used by the tests
```

### Command line
```
.venv\Scripts\python.exe agent\src\crawler.py --config agent\crawl_configs\<benchmark>.json --out agent\output\crawl\run1 [--page search_results] [--headed]
```

### Config (JSON) - everything app-specific goes here
```json
{
  "app": "<benchmark>",
  "start_url": "https://<benchmark host>/",
  "allowed_domains": ["<benchmark host>"],
  "viewport": {"width": 1440, "height": 900},
  "limits": {"max_states_per_page": 25, "max_actions_per_state": 30, "max_depth": 3, "action_timeout_ms": 30000},
  "deny_actions": ["place order", "pay now", "submit payment", "delete", "sign out", "log out"],
  "inputs": {"search": "<a product word>", "email": "qa.automation@example.com"},
  "pre_actions": [ "...actions run once after opening start_url: country popup, cookies..." ],
  "pages": [
    {"name": "home", "reach": []},
    {"name": "search_results", "reach": [
      {"action": "click", "target": {"css": "form[name=\"simpleSearch\"] >> visible=true"}},
      {"action": "fill",  "target": {"css": "input[name=\"q\"] >> visible=true"}, "value": "${search}"},
      {"action": "press", "key": "Enter"}
    ]},
    {"name": "product", "reach": ["..."]},
    {"name": "cart", "reach": ["..."]}
  ]
}
```
- `reach`: the actions that bring the crawler from `start_url` (after `pre_actions`) to that page. A target is
  `{"css": ...}`, `{"role": ..., "name": ...}` or `{"text": ...}`; values may use `${input}`.
- Take the benchmark app's steps and locators from `agent\generated\<benchmark test>\generated_test.robot`. The cart page is reached by adding a
  product to the bag. Do not go past the checkout email page.

### The iterative page loop (the core of the task)
For one page:
```
open start_url, run pre_actions, run the page's reach actions, wait until settled
S0 = scan -> state 1; queue = [S0]
while queue not empty and limits not reached:
    S = queue.pop(0)
    for each candidate action of S (from S's own scan, in scan order):
        skip if denied, already tried in S, or leads outside allowed_domains
        restore S                  (see "Restoring a state")
        before = scan of S (reuse the stored one if the page is unchanged)
        screen.markUserAction(); perform the action; wait until settled
        after = scan
        effects = compare(before, after) using compare_scans + URL + open dialogs
        if no effect: record transition S -> S with status "no_change"; continue
        T = state id of after
        if T is new: save its scan + screenshot, add T to queue (if depth < max_depth)
        record transition S -> T with effects
```
- **Candidate actions** come from the scan: elements whose role or tag is clickable (link, button, tab, menuitem,
  checkbox, radio, switch, combobox/select, summary). Text inputs get `fill` with a value from `inputs` when the
  element's name/label/placeholder matches an input key, otherwise they are skipped and listed in the report.
- **Leaving the page:** if the action navigates to another URL path, record the transition to that new state (scan it
  once) but do not explore it from this page. Query-only changes (filter, sort) stay on the same page.
- **Restoring a state:** first try the cheap way (close the dialog / press Escape / go back) and check the state id;
  if it does not match, reload: open `start_url`, run `pre_actions`, `reach`, then replay the recorded actions that
  led to S. Record which way was used.
- **Settled:** after an action, wait for `load` if a navigation started, then until the DOM has had no mutations for
  500 ms (same idea as the recorder's `QUIET_MS`), capped at `action_timeout_ms`. Clicking before the page's scripts
  have loaded silently does nothing on this site (seen in `generated_test.robot`), so also wait for `load` after
  every `reach` navigation.

### State identity
`state_id` = short SHA-256 of:
- the URL: scheme + host + path + query parameters sorted by key, without tracking parameters (`utm_*`, `gclid`,
  `fbclid`, and keys in config `ignore_query_params`);
- the sorted visible scan elements as `role|accessibleName` (numbers that look like counts or prices replaced by `#`);
- the accessible names of open dialogs.
Two runs of the same config must produce the same state ids.

### Safety
- Never act on an element whose accessible name or text contains a `deny_actions` entry (case-insensitive). Record it
  as `skipped` with the reason.
- Never navigate outside `allowed_domains` (record such links as `skipped`, `"reason": "external"`).

### Output folder (`--out`)
```
agent\output\crawl\run1\<page name>\
  states.json          [{ "state_id", "n", "url", "title", "depth", "reached_by": transition id, "scan": "scans\\<n>.scan.json" }]
  transitions.json     [{ "id", "from_state", "to_state", "action": {"type", "element_key", "selector", "value"},
                          "effects": {"url_changed", "left_page", "dialog_opened", "dialog_closed",
                                      "added": [keys], "removed": [keys], "changed": [keys], "restyled": [keys],
                                      "noise_ignored": n},
                          "status": "ok" | "restyled" | "no_change" | "skipped" | "failed", "reason",
                          "restore": "cheap" | "replay",
                          "duration_ms" }]
  scans\<n>.scan.json  recorder-format scan of each state (n = 1, 2, 3 ... ; 1 = the page as it arrived)
  screenshots\<n>.png  one per state
  crawl_report.json    counts, timings, skipped / failed actions, limits hit, config used
```

---

## 4. Milestones and acceptance

Do them in order. After each one, run the commands, paste the real output, then commit.

### M1 - Scan comparison and state identity
- `compare_scans(before, after)` and `state_id(scan, page)` as described above (no browser needed).
- Unit tests with small hand-made scan dicts: identical scans -> no change; a dialog element added -> added +
  `dialog_opened`; an element's `aria-expanded` flipped -> changed; prices/counts in names do not change the state id.
- **Accept:** tests pass.

### M2 - One action, transition detection (DONE)
- Built in `agent\src\crawler.py`: `act(page, before, action, scan, inputs=, noise=, options=)` returns
  `(after_scan, transition)`. It uses `perform` (click / hover / fill / press / select / check / uncheck on a target
  `{"css"}`, `{"role","name"}`, `{"text"}` or `{"element": scanned element}`), `ActivityWatch` + `settle`
  (navigation -> `load`; the action's fetch / XHR calls; no element inserted or removed for `quiet_ms`) and
  `calibrate_noise` (keys that change while nobody acts; ignored when judging an action).
- Status: `ok` (URL, dialog, added, removed or changed), `restyled` (only classes changed - a real "selected" or
  noise; never a new state), `no_change`, `failed` (`after_scan` is None, `reason` says why).
- Tests: `agent\tests\test_crawler_actions.py` against `agent\tests\fixtures\pages\` served by a local HTTP server.
  M3 builds on these functions; do not change their behaviour without updating those tests.

### M3 - The iterative page loop (DONE)
- Built: `candidate_actions` (from the state's own scan: buttons, tabs, checkboxes, selects -> `select_other`, text
  fields with a matching `inputs` value, same-page links; links to other pages are recorded as `link` with their
  URL, not clicked; denied / external / disabled / volatile skipped with the reason) and `PageCrawl` (breadth-first
  over states, restore by Escape / Back / replay in a fresh browser context, limits, output files).
- Changes found necessary on real sites (all generic): state ids include control states (checked, expanded,
  selected, pressed, disabled, chosen option, filled) and tell alike controls apart by order; `add_form_values`
  adds live form values to scans (password fields only "filled"); `block_request_patterns` aborts ad / tracker
  requests; `volatile_signatures` (two page loads) leaves content that changes between loads out of state ids and
  candidates; browser alerts and new tabs are recorded; an HTTP error or empty page fails the page; page loads
  are retried on network errors.
- Validated on the public practice site `practice.expandtesting.com` (config
  `agent\crawl_configs\practice_expandtesting.json`, not the original benchmark target). Tests:
  `agent\tests\test_crawler_pages.py`.

### M4 - All pages and pipeline integration (DONE)
- Built: `crawl_pages`, `export_library` (`<library>/<app>_<page>/<n>.scan.json`, the orchestrator's scan-library
  layout) and, in `agent\src\orchestrator.py`, `--crawl-config` / `--crawl-site` / `--crawl-out` (crawl first, use
  its library as `--scans-dir`) and `--stop-after <stage>`. Without the flags the orchestrator behaves as before.
- Tested: `test_orchestrator_crawl_then_prune_and_merge` runs crawl -> prune -> merge on a fixture site.

### M5 - Site mode: discover and crawl up to N pages (DONE: `crawl_site`, `page_template`; tests in
`agent\tests\test_crawler_pages.py`; validated with 20 pages of `books.toscrape.com`, config
`agent\crawl_configs\books_toscrape.json`)
- New config section `"site": {"max_pages": 20, "max_pages_per_template": 2, "exclude_url_patterns": [...]}` and
  CLI flag `--site`. Starting from `start_url` (after `pre_actions`), discover pages from the same-domain links of
  each scanned page (navigation menus first, in scan order), breadth-first, until `max_pages` pages are crawled.
- A "page" is a URL path. Pages of the same template (same path shape, e.g. two product pages `/<id>.html`, or two
  category pages) count against `max_pages_per_template`, so 20 pages cover different kinds of pages, not 20
  products. Derive the template from the path in code (digits / ids replaced), not from rules specific to one application.
- Each discovered page is reached by direct navigation to its URL (after `pre_actions`), then explored with the
  M3 page loop. Pages listed in `pages` (with `reach` steps) are crawled first and count toward `max_pages`.
- Write `site.json` in the output folder: every discovered page (URL, template, crawled or skipped and why,
  number of states and transitions, duration).
- Resume: if the output folder already holds finished pages, `--site` skips them, so an interrupted crawl can
  continue.
- **Accept:** a site crawl with `max_pages: 3` finishes and `site.json` lists 3 crawled pages of different
  templates; then a full run with `max_pages: 20` is started (the supervisor runs and checks it).

---

## 5. Definition of done
- All five milestones accepted with pasted command output.
- Nothing in `agent\src\scan_page\` or `agent\src\page_scanner.py` changed (`git diff --stat agent\src\scan_page agent\src\page_scanner.py` is empty).
- `agent\src\crawler.py` contains no strings, URLs or selectors specific to one application (`Select-String -Path agent\src\crawler.py -Pattern <benchmark>` returns nothing).
- `.venv\Scripts\python.exe -m unittest discover -s agent\tests -v` passes.
- A short `## Crawler` section in `readme.md`: usage, config, output.
- Final message lists: files created/changed, how to run, known limitations.
