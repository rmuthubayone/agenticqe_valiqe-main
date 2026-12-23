# Crawler improvements

Measured on a client's commerce site, its development environment (step timer `timing_s`, `run_summary.json`):

| Run | Pages / hour | Light pages | Seconds / action | Notes |
|-----|-------------:|------------:|-----------------:|-------|
| 2026-10-04/05, 9 h, 6 workers (`<client>_long`) | ~29 | - | ~20 | 60% of actions failed (hidden skip links, search box), 43 pages lost to an internet outage, 10 to HTTP 429 |
| 2026-10-05, 75 min, 6 workers (`C:\crawl\<client>_v2`) | 64 | 57 of 83 (median 29 s) | 29 | 14 page types, 0 x 429, undo used 29 x, scans 86 of ~460 worker-minutes |
| 2026-10-05, 66 min, 6 workers (`C:\crawl\<client>_v3`, round 4) | 73 | 54 of 80 (median 20 s) | 24 | full pages 6.7 min (was 8.1); 0 click timeouts (321 not actionable in ~1 s); 1,492 repeated controls sampled out; but 37 min scanning the platform's developer toolbar frame (fixed: `frame_exclude_patterns`, defaults.json) and 50 x 5 s on a read-only search field (fixed: editable check) |

## Done

- 2026-10-04: saved session after pre_actions; Escape only when something opened;
  `block_resource_types`; shared header / footer controls tried once; generic popup and overlay
  handler; parallel workers; progress lines; step timer; crawl log; run summary; partial writes;
  browser crash recovery.
- 2026-10-05: in-page anchors skipped; 5 s wait for a target; no reopen after a click that never
  happened; failed shared controls count as tried; waits out outages and 429 / 5xx;
  **flows** (pages reached through earlier steps); **sitemap seeding**; **adaptive pacing**
  (slow-load threshold 30 s after the validation run); **near-duplicate URLs**; **page types by
  structure** (first 2 of a type full, the rest scan + links); **undo before replay**; **quick
  state check**; **error snapshots**; **`--max-hours`**; **retry pass**.
- 2026-10-05 (round 4): **S1** no scan after an action that changed nothing (`skip_unchanged_scan`);
  **S2** ~1 s check that a target can be acted on (`limits.precheck_ms`: hidden / covered controls are
  `skipped`, `not actionable: ...`); **C1** repeated controls sampled per group (`limits.sample_repeated`, 3);
  **S5** light pages without screenshot, the wait for earlier pages' types timed as its own step;
  **O2** `page_types` in `run_summary.json`; **C3** same-site iframes scanned and crawled (`scan_frames`).
  Measured on the client site (v3 row above). Then: frames excluded by `frame_exclude_patterns` with shared defaults
  (`crawl_configs/defaults.json`: the commerce platform's developer toolbar); read-only fields skipped by the precheck.
- 2026-10-07: a continued pass has its own `max_states_per_page` (10 of 31 pages with gaps could gain only one state
  per rerun: the earlier passes' states counted); `coverage.json` `next_run` says what a rerun really does;
  **rounds**: site mode starts again from the pages still missing something (gaps, network / busy-server failures)
  until nothing is missing, a round finds nothing new, `site.max_rounds` (5, `--rounds`) or `--max-hours`.
- Open from v3: S1 rarely applies on a site that changes on its own (14 scans skipped of 40 unchanged actions) -
  ignore changes inside parts known to change on their own (volatile content) when deciding "nothing changed".
- 2026-11-24 (GAP-10): **more items of a list**. A page that grows when scrolled to its end is scrolled while it
  grows, on every open (`limits.scroll_rounds`, 5; 0 turns it off; `limits.scroll_wait_ms`, 1000 per round); the
  crawl report's `lazy_loading` says what the first open found. Every page of a list (`?page=3`, `?offset=40`: a
  parameter in `crawl_words.json` `paging_params` with a number) is the list's own page in site mode; the report's
  `paging` lists its other pages, the next and previous page links (`next_page` / `previous_page` words, `rel`), each
  with its address and selector, so a test can go to the next page or to page 3. Only the first page's next page is
  opened; the other page links are recorded, not clicked. A "Load more" (`show_more` words) that added items is
  listed under `reveal_more`, and is clicked again at most `limits.max_show_more` (2) times in a row. A config's
  `words` adds its own paging parameters and words, in any language.

## Open - consolidated list

### Speed of full page crawls (26 full pages took ~8 min each in the 75-minute run)

| # | Improvement | Evidence | Gain |
|---|-------------|----------|------|
| S1 | (done) **Skip the scan after an action that changed nothing**: compare the quick fingerprint before and after; scan only when it differs | scans are the largest step (86 min); 40 `no_change` actions each still scanned | ~4-16 s per unchanged action |
| S2 | (done) **Leave out controls the scan shows as invisible** (zero size, off screen, inside a closed menu or carousel slide) before trying them | 144 click timeouts (5 s each) in 75 min | ~12 worker-minutes per hour |
| S3 | (done 2026-10-07) **Hover the parent menu before clicking a menu item**: a target that is there but hidden gets its visible ancestors hovered, nearest first, until it shows. This happens in every action and in the precheck, so replays of menu clicks work without extra path steps | 16 replays failed on `#new-featured` (a menu item visible only on hover) | fewer failed restores |
| S4 | (done 2026-10-07) **Note states that do not replay the same way** (13 "replay reached another state") and stop retrying them: after 2 such replays the state's other actions are left; coverage lists `states_not_replayable` and `actions_left_unreplayable`. They are not gaps for a rerun | 13 failed restores | fewer wasted replays |
| S5 | (done) **Cheaper light pages**: one scan, no screenshot, no popup wait on later opens | light pages ~29 s | maybe ~20 s |

### Coverage

| # | Improvement | Why |
|---|-------------|-----|
| C1 | (done) **Sample repeated controls** (2-3 per filter group / size list / swatch set) | a listing page spends its budget on the first filter group |
| C2 | (done 2026-10-07) **Fill unknown fields with type-based values** (email, number, date, text) - ZAP practice (E) | forms without an `inputs` match are skipped |
| C3 | (done) **Scan same-origin iframes** too (the scanner works on a frame like on a page) | forms / widgets inside frames are invisible today |
| C4 | (done 2026-10-07) **Flows without a redirect**: also follow a link through its path when the page opened directly differs a lot from the one reached through the path (empty cart shown on the same URL) | flows trigger only on redirects today |
| C5 | (done 2026-10-07) **Ignore chosen page parts in the state id** (`ignore_selectors`: a clock, a cart count) - Crawljax practice (H) | if a run shows false new states |

### Signed-in pages and journeys (the user chose options 1 and 2; built 2026-10-07; J6 and P1 followed - P1 is the route's identity filter, `crawl_scans.Graph`)

Pages behind a sign-in, a filled bag or a form (checkout, payment, My Account) are not crawled: the
crawler has no identity and no data to get there. What exists already and is reused: `pre_actions`,
`pages[].reach` (required steps after the page opens), the saved session (`reuse_session`,
Playwright `storage_state`), `inputs` (values matched to fields by name), `deny_actions`, and
password fields scanned as `filled`, never their value.

| # | Improvement | Why |
|---|-------------|-----|
| A1 | (done) **Identities**: config `identities` {name: login steps, `signed_in` check, session file name, own `deny_actions`}. `crawler.py --sign-in NAME` opens a visible browser, runs the login steps (or waits while a person signs in: MFA, captcha), waits for `signed_in`, saves the session to a git-ignored file (`agent/output/sessions/<app>_<name>.json`) | a signed-in crawl without credentials in the config |
| A2 | (done) **Crawl as an identity**: a page or journey with `"identity": NAME` opens from that identity's session (a clean open goes back to it, not to a guest); after opening, `signed_in` is checked. If the session is gone: one silent re-login (when the login steps can run), else the page fails with "session expired: run --sign-in NAME" and no more pages start for that identity | guest pages must never be recorded as signed-in ones |
| A3 | (done) **Identity in the output**: `crawl_report` records `identity` (and `journey`); a page or journey crawled as an identity has its own name and folder, and `--identity` gives the run its own out folder (`<app>_<identity>`). State ids are unchanged: guest and signed-in states are in different folders, so they never merge | guest and signed-in states never merge |
| A4 | (done) **Secrets**: `${env:NAME}` values are read only when an action runs. Transitions, paths and reports keep `${env:NAME}`; nothing writes the value. A test checks that no output file holds an env value | credentials stay on the user's machine |
| J1 | (done) **Journeys**: config `journeys` [{name, identity, steps, reset}]. Steps are the usual actions plus `{"crawl": "<name>"}` checkpoints, `{"expect": {"text" or "url"}}` checks and `"stop": true`. Each checkpoint becomes a page entry whose `reach` is the steps before it (`<journey>_<checkpoint>`), so opening, restoring and crawling work as they do now | checkout, bag and search results are reached the way a user reaches them |
| J2 | (done) **Broken journeys fail clearly**: a failed `expect` or step fails that checkpoint ("journey checkout_guest broke at step 6: 'Added to bag' not shown"); later checkpoints of the journey are skipped, not crawled in the wrong state | no wrong states in the crawl |
| J3 | (done) **Form profiles**: `inputs` holds the test address, phone, postcode and the payment provider's published sandbox card numbers, and may name a secret (`${secret:...}`); fields no input matches get type-based values (C2) | address and payment forms can be filled |
| J4 | (done) **Side effects**: `reset` steps run before each open of a journey checkpoint (empty the bag). Checkout journeys start as a guest first; a signed-in bag is kept on the server and grows with each replay | replays do not pile up items |
| J5 | (done) **Safety, three layers**: (1) `deny_actions` are never clicked while exploring (exists: place order, pay now); journey steps are checked against them when the config loads; (2) a `stop` checkpoint is scanned and explored, but its form submit buttons are not clicked; (3) `block_request_patterns` for the payment provider's authorise calls, as a net | no order is placed, no payment is made |
| J6 | (done) **Payment fields in a cross-origin frame**: `frame_allow_patterns` (frame URL) lets a provider's frame be scanned; other cross-site frames stay out. Its elements' selectors go through the iframe (`iframe#card >>> #cardNumber`, dom_pruner), so locate, Robot and Playwright find them; the framework locator file gets a `frame` hop. Card numbers are never generated (journey step with `${secret:...}`). Which pattern a site's provider needs is known after the first checkout crawl | card forms of payment providers |
| P1 | **Pipeline**: the route (`crawl_scans.py`) uses the states of the identity a test needs: the test's own `identity` field, else config words in its objective / preconditions ("signed in", "logged in"), else guest. The generated suite then opens with that identity's login (Browser `New Context` with the saved session, or the login steps) | signed-in tests run signed in |

Milestones: (1) A1-A4 with a local fixture site (a login form and a cookie) - done; (2) J1-J5 with a fixture
journey (product, add to cart, checkout, payment) - done; (3) a client's config: `checkout_guest` up to the payment page and
`account_registered`, crawled on its development site, coverage reported; (4) P1. Needed from the user
before milestone 3: a test account on the development site (never sent or written). The user gives the credentials in a git-ignored JSON file (`credentials_file`); still needed:
confirmation that the site's payments are a sandbox, and the rule that no test order is placed.

### Plain text and the site boundary (done 2026-10-08)

| # | Improvement | Why |
|---|-------------|-----|
| T1 | (done) **Text pass**: short visible plain texts (prices, counts, messages) added to every scan, described by the scanner's own profile code. They are marked `textPass` and `ignoredInState`: no state, never acted on, and used by the locator only for Read / Verify / Wait. Config `text_pass`, `text_pass_max` (80), `text_pass_max_length` (80) | the scanner records no plain text, so Read / Verify on a price had nothing to locate; the scanner may not be edited (AGENTS.md) |
| T2 | (done) **Nothing outside allowed_domains is crawled**: a page landing off the site fails; an action going there is recorded `left_site` and its page not added | `verify_crawler.py` found 36 pages of a client crawl with states on the client's live site (development pages redirecting to it, up to 6 states each) |

### Output for test generation / Agent 2

| # | Improvement | Why |
|---|-------------|-----|
| O1 | (parked) **Record each action's network calls** (XHR / fetch method + URL) - Katana practice (D) | which backend API each button / form uses |
| O2 | (done) **Page-type summary** in `run_summary.json`: each type, its pages, its fully crawled representatives | the input Agent 2 needs per page type |

### Operations

| # | Improvement | Why |
|---|-------------|-----|
| R1 | (done 2026-10-07) **Auto-scaled workers** from free CPU / memory - Crawlee (I) | scans were ~4x slower when the machine was busy (16 s vs 4 s) |
| R2 | (done 2026-10-07) **Fresh session when blocked** (403 / repeated 429) - Crawlee (J) | not seen yet |
| R3 | (owner) a client's crawl config stays local - to be git-ignored by its owner | it is tracked today, so it also needs `git rm --cached` |
| R4 | (done 2026-10-08, the user approved changing the supervision file) **`verify_crawler.py`** checks the newer outputs: restyled transitions, after-action scans, `crawl_report.json`, `coverage.json`, page type names, text-pass marks, identity session files, `--credentials` (no value in any output); the protected list no longer holds the three pipeline modules tasks change. On a client crawl it found the off-site states (T2) | determinism / output checks for site mode |
