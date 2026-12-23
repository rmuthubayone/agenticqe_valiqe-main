Archived 2026-12-10: historical; superseded by the code it describes, `agent/src/app_index.py` (its module docstring).

# Application index: state retrieval for routes, the locator and the planner

Status (2026-10-08): **phases 1-3 and 5 built**, measured on the three test cases (below); phase 4 (meaning search) not needed so far.
`agent/src/app_index.py`, SQLite backend.

Phases 2-5 results (before / after runs of change_region, skip_change_region and purchase_test
through route, plan, locate, pages and generate):
- **Built and kept:**
  - `step_states` names, per step, the scan its element was found in (`element_scan`: for a click that opened
    another state, the scan before it) and the page label.
  - **Closest states** for a step no state shows (index word table): purchase_test step 14 now reads "not in any
    crawled state; closest: ... (bag view)" - the words are on product pages' mini-cart, the bag itself was never
    crawled.
  - **Phase 3:** a step the locator does not locate is placed on the page the route ran it on (`route_pages.json`,
    `local_Agent.py --route-pages`) instead of staying on 'Application'. On the three tests every unlocated step
    is one the route did not place either, so their pages did not change.
  - **Phase 5:** `template_check.py` checks every generated locator on every crawled page of its page type (up
    to 40 scans): unique / ambiguous / absent, `run_report.json` `template_check`, a warning for an ambiguous one.
    purchase_test: Add to Bag unique on 39 of 40 product scans, no locator ambiguous anywhere.
- **Tried and not kept - per-step pools (phase 2, item 1):** narrowing a step's candidates to the elements of its
  route state gave change_region step 11 ("Below size, Click 7") a **wrong** match (the WOMEN link;
  before: NO_MATCH). A step whose route state is reliable is already bound to its element and skips the search, so
  the narrowing only reaches steps the route placed without close wording - weak evidence. It also showed two
  existing weaknesses: the route stayed on a listing for "Click on Sample Product Two" instead of following the link, and
  the evidence gate let any link pass for a target as short as "7". **Both fixed** (2026-10-08): rules 3a / 3b
  follow a clicked link to its page (a page a look-alike link opens stands in for one not crawled), and a merged
  key's scan suffix ("womenLink@7") is no word of the element.
- **Phase 4 (meaning search):** not built. The recall rule allows it only when exact search misses a state that
  exists; the unmatched steps (purchase_test 14, 16) are on pages the crawl never reached (bag, checkout).
- **The rest, built 2026-10-08** (before / after runs of the three tests, `--fresh`; the step results are the same
  except where said):
  - **Timeline from the route (5.2):** each step's route state is its timeline bound (`route_scan` in
    `test_case.bound.json`; it only narrows, as the look-ahead bound). purchase_test step 16 "Type ... in the email
    field": before, the newsletter field of the page the route reached for step 17, with a model-guessed
    pre-action; now NO_MATCH - the checkout page with the email field was never crawled.
  - **Reveal actions from the crawl (5.3):** `crawl_edges` (the crawl's action between two scans of the route);
    the crawl's click is the pre-action (`method: crawl`, it runs) only when its recorded effects added the step's
    element. A state reached by a click that did not add it is no evidence: the listing state holding the Terrain
    Product tile was reached by a country-selector click whose effects are the selector's dialog - the tile came with
    the page. The three tests: step 5's pre-action (the country list) is now backed by the crawl (it was ARIA);
    purchase_test step 11's model-guessed pre-action stays (no crawl click added the tile).
  - **Ranking (5.4):** reordering alone made the 3B model pick worse (purchase_test 4.1 "Currency is the local one": the
    header's region selector instead of the popup's currency button, which it picked from the other order). Kept as:
    the candidate showing only the step's words and closer than every other is **chosen by code** (4.1 is the
    button again); otherwise the order is only what the model sees. Model decisions on purchase_test 6 -> 4.
  - **Names from the element (6.2):** a keyword the model could not name is named after the element the route
    bound (`route_elements.json`, `local_Agent.py --element-names`), when the label has two words or more, names the
    step's target and holds no test value. Not shown to the model; no plan changed on the three tests.
  - **Keyword reuse (6.3):** the same body on a page (locator, action, arguments) under another test's name is that
    keyword: skip_change_region now calls "Wait Popup Overlay" and "Verify Home" of change_region
    instead of near-duplicates (reported when publishing).
  - **Template-aware data steps (4):** a data locator (`role=link[name="${size}"s]`) is checked on the pages of its
    page type: the scans it fits, how broad it is (elements per scan), and whether the test's own value is there.
    purchase_test: size "1 K" is on 5 of 40 crawled product pages; the product "Sample Product One" on none
    (the route's example stood in for it). Fix found on the way: template_check had matched pages by crawl label
    only, so after the page types were named it checked nothing - it now takes type names too.
- Planner repeatability (checked 2026-10-08): the same input gives the same plan - change_region planned
  5 times and purchase_test 3 times, every name the same. The "Select Product ..." / "Click ..." difference seen
  earlier came from changed input (the test's step texts were edited between those runs). A name starting with
  another action's verb ("Select Product Women", "Select Size 7" for a click step) now gets the step's own verb by
  code ("Click ...", a plan warning), so that drift cannot reach the keywords.

Phase 1 results on the large-site crawl (1,521 page folders, 1,928 scans):
- Index: built in 28-45 s, 82 MB (`<crawl output>/app_index.sqlite`; the scans are 1.1 GB). Later crawls re-read only
  pages whose files changed; `crawler.py` updates it after each run (`--no-index` skips), and the route updates it
  before using it.
- Routes: **the same** on all three test cases as before (scans, route lines, unmatched steps, bindings, data
  decisions; compared with a run before the change). A cold route: 46.4 s -> 0.8 s (change_region),
  purchase_test 2.4 s.
- How: the index keeps each scan's element records (the ones `state_texts` built) and the words on each scan. For a
  step, it names the scans that *can* show the evidence (`may_show`: a superset, so nothing the route finds today
  is lost), and only those are checked with today's exact rules. Page records come from the index; a page's
  transitions are read only when the route stands on that page.
- `run_report.json` gets `step_states` (step, page, state, scan, how), for phases 2 and 3.
- `QE_APP_INDEX=0` turns it off (the scans are read as before).

Today each test re-reads the crawl's scans to find its route. This change builds a crawl-time
**application index**, a graph of states and transitions plus searchable element text. The route,
the locator agent and the planner query it instead. Retrieval only *proposes* states and elements;
the existing code rules and the evidence gate still decide, and NO_MATCH is still what a step gets
when nothing passes.

---

## 1. Why (measured on the large-site crawl, 2026-10-07)

| | |
|---|---|
| crawl | 1,526 page folders, 1,879 states, 1.1 GB of scans |
| transitions | 275,444: 230,739 `link` (page to page), 43,204 `skipped`, 686 `ok`, 675 `failed`, 126 `no_change`, 14 `restyled` |
| route for `purchase_test` (`select_for_test`, profiled) | 48 s on its own, 80-140 s inside the orchestrator |
| where that time goes | `state_texts` 43.7 s of 48 s: 6,611 scan reads and JSON parses, 354k `element_words` calls |
| why | `shows()` is called 9,864 times; rule 3 ("nearest state showing it", then "any crawled state") checks state after state, and each new state means parsing its scan |

The graph itself is small. Walking it costs nothing; what costs time is reading scans to learn what each state
shows. A precomputed index removes that. **The storage is not fixed** (section 3.1): the pipeline talks to
an index *interface*, and the backend behind it (files, SQLite, a graph DB, a vector DB) can be swapped
without changing the route, the locator or the planner.

Three problems besides speed:
- **Locator pools come from all merged route scans.** `prefilter_pool` runs over every element of the
  test's merged file, and the order of states comes from scan numbers (`timeline_upper_bounds`,
  `assign_scan`). The route already knew which state each step runs in, but only bound steps carry that
  to the locator (`test_case.bound.json`).
- **Reveal actions are guessed by the model** (`find_reveal_action`), even though the crawl recorded the
  transition that opened the state.
- **The planner infers pages** (`assign_pages`: "has no recorded page ... kept on 'Application'",
  "inferred: the first recorded page") instead of reading them from the state each step ran in.

---

## 2. Rules kept

- Code first, the model second. The index is code; embeddings only rank.
- **Exact search stays exhaustive.** `states_showing` over every state finds every state the current `shows()` would
  find. Meaning (vector) search can only *add* candidates, never remove one. So the index cannot lose
  a route that works today; this is the guard against silent recall loss.
- Scans stay the source of truth. The index is a cache rebuilt from them: deleting it changes nothing
  except speed.
- No application text in Python. Template and kind words come from `crawl_configs/*.json`, as now.
- Test cases are never changed.

---

## 3. The index (`agent/src/app_index.py`, new)

### 3.1 Interface, not a database

The route, the locator and the planner use only these operations. Each backend implements them all.

| operation | returns | used by |
|---|---|---|
| `state(id)` / `page(id)` | the state's / page's record | all |
| `elements(state)` | the state's element records | route rules 1-2, locator pools |
| `edges_from(state, action=None)` | recorded transitions from a state | route rule 1, locator reveal actions |
| `path(from_state, to_states)` | the shortest recorded path to any of the states | route rule 3, anchor and fill, locator timeline |
| `states_showing(evidence)` | **every** state whose elements show the evidence (exact) | route rule 3, diagnosis |
| `rank(query, within=None, k)` | states or identities ranked by meaning (optional) | phase 4 only |
| `identity(element)` / `template(state)` | the element's identity / the state's template | locator, planner (phase 5) |
| `update(crawl out)` / `is_current(page)` | re-index changed pages / staleness check | crawler, crawl_scans |

`states_showing` must be exhaustive whatever the backend: that is the recall guarantee in section 2.
A backend that can't guarantee it, for example a top-k-only vector store, can serve `rank` but not
`states_showing`.

Backend options (phase 1 uses SQLite, behind the operations above; the user may change it later):
- **JSON files per page folder.** Simplest, no dependency, enough for one crawl.
- **SQLite.** Standard library; FTS5 is available (SQLite 3.50.4 in the venv).
- **Graph DB / vector DB** (Neo4j, Chroma, LanceDB, sqlite-vec ...). When crawls grow, or several
  applications share one library.

A first backend plus a contract test suite run against every backend (same answers on the test crawl
folders) keeps them interchangeable.

### 3.2 Records (logical model, any backend)

| record | count (large-site, estimate) | what |
|---|---|---|
| `pages` | 1.5k | folder, label, entry URL, landed URL, light, template id |
| `states` | 1.9k | state id, page, n, URL, depth, reached_by, parent, left_page, scan path, scan hash, element count |
| `edges` | ~2.6k in-page + link targets resolved | from state, to state or page, action (element key, kind, option), status, effect URL, after-scan. `ok`, `restyled` and `no_change` are kept per action; `link` records are collapsed to (state, href, target page) |
| `elements` | ~354k | state, key, role, tag, name, text, words, signature, similar count, href, blocked (read-only / disabled), item flag, identity id |
| `identities` | far fewer (to measure) | one per element seen across states (same signature and name): the header search box on 1,800 states is one identity |
| `text index` | word search over `elements` | name, text, value, placeholder, title, aria-label, alt: exactly the fields `state_texts` joins today |
| `templates` | tens | states grouped by URL pattern plus element-signature set ("product detail", "category listing"); the names come from config `page_kinds` when they match, else a code name from the URL |
| `vectors` (optional, phase 4) | per state and per identity | embedding of a state's section summary / an identity's label, `nomic-embed-text`, cached by text hash as in `reference/reader/reference_index.py` |
| `meta` | 1 | index version, config hash, embed model, built at |

Build and update:
- `python agent\src\app_index.py build <crawl out>`. Incremental: a page folder is re-read only when the
  hash of its `states.json`, `transitions.json` or scans changed; embeddings are reused by text hash.
- `crawler.py` calls the update at the end of each round (`crawl_rounds`), so a recrawl of changed
  pages re-indexes only them. `--no-index` skips it.
- `crawl_scans.py` builds it on first use when it is missing or out of date (warning printed), so an
  old crawl folder still works.
- Fields are extracted with the same functions as today (`element_words`, `element_signature`,
  `normalize_text`, `tokenize_text`), so index and live checks cannot disagree.

---

## 4. Routes (`crawl_scans.py`)

`select_for_test` keeps its rules (section 1, 1b, 2, 3 of its docstring) and its outputs. Only
*how a state's contents are looked up* changes:

| today | with the index |
|---|---|
| `state_texts(state)` parses the scan | `elements(state)` (one lookup, cached) |
| rule 1: transitions of the page scanned in Python | `edges` from the current state, filtered by action |
| rule 3: `shows()` on every state in nearest-first order | `states_showing(evidence)` returns the *set* of states showing it; then `path(current, that set)` gives the nearest |
| "any crawled state" fallback | the same set, ranked by distance, then template, then the page order of the crawl |

New, all in code:
- **Anchor and fill.** Steps whose evidence matches few states (a quoted label, a URL, a distinctive
  word) are *anchors*. Steps between two anchors must lie on a path between them, which removes the
  look-alikes among template states (300 product pages). It only narrows: when no path exists, the
  current rule applies.
- **Template-aware data.** A data step ("the product ||Sample Product Three||") is matched to the template
  (product detail) instead of one crawled product, and the example element is taken from it, so the
  example is the same whichever product page the crawl happened to visit.
- **Per-step result** `step_states`: for each step, the state, how it was chosen (rule and edge), up to
  3 ranked alternatives, and the anchor flag. It goes into `run_report.json` next to `crawl_route` and
  is passed to locate (section 5).

Acceptance: the four test cases give the same routes and bindings as today (golden comparison test);
`purchase_test` routes in under 5 s.

---

## 5. Locator agent (`locator_agent.py`)

This is where the index changes how the exact element is found. The evidence gate
(`evaluate_action_evidence`, operability, data, read and visibility evidence) is **not changed**.

1. **Per-step pools from the step's state.** Instead of `prefilter_pool(step, all merged elements)`,
   the pool is the elements of the step's state from `step_states`, plus its ranked alternatives. Then
   the same prefilter. Smaller pools mean fewer model filter rounds (`run_filter_round`,
   `narrow_step_pool`) and fewer wrong picks. The merged file still gives keys and occurrences; the pool
   is a subset of it. When a step has no state (route unmatched), today's whole-file pool is used.
2. **Timeline from the graph, not scan numbers.** `check_timeline`, `timeline_upper_bounds`,
   `apply_timeline_bound` and `reachable_scans` ask "is this state reachable from the previous step's
   state along the route" (edges) instead of comparing scan numbers. Today's assumption that scan order
   is the test's order then no longer needs to hold.
3. **Reveal actions from recorded edges.** When the step's element first appears in a state the
   previous steps don't explain, the edge that led there (element key plus action) is the pre-action,
   with the crawl as evidence. `find_reveal_action`'s model call is used only when the crawl recorded
   no such edge.
4. **Ranking inside the pool.** Candidates are ordered by exact word-match rank (name, then text, then
   attributes), then by meaning (phase 4), before `decide_step` / `choose_among`. The model sees the
   likely element first and fewer candidates; the gate still checks the pick.
5. **Element identity across states.** The same control on many states is one identity. The locator
   picks one selector per identity and checks it is unique on *every* state of the identity's
   template, which answers the strict-mode concern (two `input[name=q]`) for the whole site, not one
   scan. The hidden-look-alike rule compares identities, so a look-alike filtered out of the pool is
   still known.
6. **Diagnosis from the whole index.** For a NO_MATCH step, `diagnose_step` also queries the full index:
   "the words 'view bag checkout' are together on `minicart` state 2 (page X), not on this route". Then
   the suggestion says whether to fix the test (the wording) or the crawl (the state is missing).

Acceptance: on the four tests, no MATCH becomes NO_MATCH or changes element. Model calls in locate go
down (counted from `locate.log` rounds). purchase_test step 14 gets a diagnosis naming the state that
has the words.

---

## 6. Planner (`local_Agent.py`)

The model prompt does not grow: the index is never sent to the model.

1. **Pages from the step's state.** `assign_pages` takes each capability's page from `step_states`
   (the page label, or the template name for template pages). This replaces the inference and the
   "kept on 'Application'" fallback for steps the route placed. Unlocated steps still get the warning.
2. **Names from the element.** `step_name` / `name_by_code` use the bound element's label from the
   index when the model's name is rejected. This makes code names closer to the screen ("Click View
   Bag & Checkout" from the element itself, not the step's words only).
3. **Reuse across tests.** Two tests whose steps hit the same identity on the same template get the
   same keyword name and page, so `pages/*.resource` collect shared keywords instead of near-duplicates
   (`check_reuse` gets the identity as a fact).

Acceptance: the "has no recorded page" warnings go away for every routed step on the four tests;
plan names unchanged where the model's name was accepted.

---

## 7. Phases (in order, each committed after its tests pass)

| # | What | Files | Done when |
|---|---|---|---|
| 1 (done) | Index build and update (lexical plus graph), `crawl_scans` reads it, `step_states` in the report | `app_index.py` (new), `crawl_scans.py`, `crawler.py`, `orchestrator.py`, `tests/test_app_index.py` (new) | same routes on the 4 tests (golden), route < 5 s, index rebuild after one page changes re-reads only that page |
| 2 | Locator: per-step pools, graph timeline, recorded reveal edges, ranking, diagnosis from the index | `locator_agent.py`, `orchestrator.py` (passes `step_states`) | section 5 acceptance |
| 3 | Planner: pages and names from the index | `local_Agent.py` | section 6 acceptance |
| 4 | Recall check, then embeddings only for what exact search misses | `app_index.py`, a recall report in `crawl_scans.py` | a report of steps whose state exact search did not find; embeddings are added only if that list is not empty, and must fix entries on it without changing the golden routes |
| 5 | Templates and identities | `app_index.py`, `crawl_scans.py`, `locator_agent.py` | data steps bind to the template; selector uniqueness checked per template |

Phase 4 is last on purpose: the measured cost is parsing, not meaning, and exact search plus the
graph may be enough. Embeddings follow the pattern already proven in `reference_index.py`: BM25 plus
`nomic-embed-text`, fused by RRF, cached. With no numpy and CPU only, element-level vectors (hundreds
of thousands) are embedded per *identity*, not per element row, and only if phase 4 shows a need.

---

## 8. Risks and open questions

- **Template detection** is a heuristic: URL pattern plus a shared signature set. Wrong grouping would
  merge different pages, so templates only rank and never replace exact state evidence. To check on the
  large-site crawl before phase 5.
- **Index size.** About 354k element records plus the text index; expected well under the 1.1 GB of
  scans. To measure in phase 1.
- **Stale index.** Every lookup checks `meta` (index version, config hash) and the page hashes it uses;
  a mismatch rebuilds that page, so a stale answer is never given silently.
- **Tests.** Fixtures build a small index from the existing test crawl folders (`test_crawler_pages.py`
  pages). No test is weakened; the golden-route test pins today's behaviour before phase 1 changes code.
- **Open decisions for the user:**
  - the backend (section 3.1). It can change later without touching the route, locator or planner code;
  - one index per crawl output, or a shared library across crawls and applications. The shared library
    is needed later for the scan library in `docs/archive/HANDOVER.md` / scan scaling.
