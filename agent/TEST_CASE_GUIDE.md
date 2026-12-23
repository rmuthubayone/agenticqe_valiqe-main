# Writing test cases for the agent pipeline

How to write `test_cases/<test>/test_case.json` (in the installation's workspace, or uploaded in the portal) so the
pipeline turns every step into a working page method of the project's framework (Playwright TypeScript, JavaScript
or Python, pytest, or Robot Framework). The rules below are the ones the code applies (`agent/src/action_catalog.json`,
`agent/src/test_case_format.py`, `locator_agent.py`, `local_Agent.py`); a step that breaks them is usually not
located, or the plan is rejected.

## 1. File structure

Steps are plain sentences; the action of a step is the first action word in it (section 3):

```json
{
    "name": "Change Delivery Region From Europe To North America",
    "objective": "What the test proves, in one sentence (read by people, not by the model).",
    "steps": [
        "Open the application.",
        "Verify that the currency is \"EUR\"."
    ],
    "expected_results": [ "Step 2: the currency is EUR." ]
}
```

The older form, one object per step, is still read, and its own `action` is kept:

```json
    "steps": [
        { "step": 1, "action": "Open",   "description": "Open the application.", "page": "Home" },
        { "step": 2, "action": "Verify", "description": "Verify that the currency is \"EUR\".", "page": "Home" }
    ]
```

| Field | Needed | Used for |
|---|---|---|
| `name` | recommended | the test's name in the framework (else "Generated Test") |
| `objective` | optional | test documentation; the application URL if it contains one |
| `steps[]` | yes | one sentence per step, written by the rules below; its first action word (section 3) is the action |
| `steps[].step` | older form | step number, 1, 2, 3 ... |
| `steps[].action` | older form | one action word from the table in section 3 (kept as written) |
| `steps[].description` | older form | what to do, written by the rules below |
| `steps[].page` | recommended | picks the scans (must equal the recorder's page label, the part before "/"); the page file the keyword goes to |
| `expected_results` | optional | checked: each becomes a Verify after the step it belongs to (section 4.2) |
| `steps[].expected` | optional | the step's own expected result, checked right after it (section 4.2) |
| `identity` | optional | the signed-in user the test runs as, a crawl config identity (`"registered"`): its route uses the states crawled signed in, and its suite opens from that identity's saved session. Without it, an objective saying the user is "signed in" / "logged in" picks the crawl's only identity. A test whose own steps sign in needs none |
| `steps[].data` | optional | the step's test data kept apart from its text (an Excel "Test Data" column): the value an Enter, Select or Verify step uses when its description has no `\|\|marked\|\|` value. Example: `{"step": 9, "action": "Enter", "description": "Enter the search term in the search box", "data": "Running Shoes"}` |
| `steps[].element` | rarely | the merged element key the step works on. The orchestrator writes it for crawl runs, from the route's bindings, into a copy (`test_case.bound.json`); your file is not changed. A bound element is used only when it passes the evidence check and the page-state timeline, else the element is searched as usual. Write it yourself only to pin a step to an element you know (the key from `merged_elements.json`) |

## 2. Rules for every step

1. **One action on one element per step.** "Click Save and verify the message" is two steps.
2. **Name the element as it reads on screen, plus its kind**: `the "Save & Continue" link`, `the Email field`,
   `the country dropdown`, `the Support menu`, `the "We deliver to Europe" popup`.
   Kind words: button, link, field, box, dropdown, list, option, menu, tab, checkbox, radio, switch, heading,
   banner, popup, dialog, message, icon, image.
3. **Quotes, one per step, for one thing:**
   - Click / Wait / Hover / Scroll / Focus / Clear / Check: the element's exact on-screen label.
     The element must contain that text (case does not matter), so look-alike elements are rejected.
   - Enter / Upload / Press: the data to type, the file, or the key.
   - Select / Verify: the value (the option to choose, the text expected).
   Two quoted phrases in one step must both be on the element - usually not what you mean.
   Data that changes from run to run (a product, a size): section 8.
4. **Data exactly as on screen**: `"North America (English)"`, not `"North America"`.
5. **Steps doing the same thing to the same element are worded the same**, except for the value, so they
   share one keyword: `Verify that the currency is "EUR".` / `Verify that the currency is "USD".`
6. **A step must be more than "verb + element"** for Verify / Wait steps: `Verify Stay in touch popup.` is
   rejected (the keyword name would just copy the step); `Verify that the "Stay in touch!" popup is displayed.`
   works.
7. **End with a Verify step** after the last action, so the test proves the action worked.
8. **A page, or something on it**: "Wait for the Home page to load" checks the page itself (section 4.1): that it
   loaded and its recorded title. To prove a specific state of the page, name something visible in it:
   `Verify that the "Shop by occasion" heading is displayed.`

## 3. Actions

Start the step with one of the words (any case; "clicks", "selected" count too). The generated keyword is the page method that ends up in the framework's page file, in its language.

| Action | Words | Write the description like | Generated keyword |
|---|---|---|---|
| Open | open, navigate, go to, goto, launch, visit | `Open the application.` (URL from the objective or the scans) | `New Page    ${url}` |
| Go back | go back, navigate back, back | `Go back to the previous page.` | `Go Back` |
| Reload | reload, refresh | `Reload the page.` | `Reload` |
| Click | click, double click, right click, tap, save, submit | `Click the "Save & Continue" link.` | `Click` |
| Enter text | enter, type, fill, input | `Enter "jane@example.com" in the Email field.` | `Fill Text    <field>    ${email}` |
| Clear | clear | `Clear the Email field.` | `Clear Text` |
| Press a key | press, press key, hit | `Press "Enter" in the search box.` / page level: `Press "Escape".` | `Press Keys` / `Keyboard Key    press` |
| Check | check, tick | `Check the "Accept terms" checkbox.` | `Check Checkbox` |
| Uncheck | uncheck, untick | `Uncheck the "Newsletter" checkbox.` | `Uncheck Checkbox` |
| Select | select, choose, pick | `Select "North America (English)" from the country dropdown.` | native list: `Select Options By    label`; custom dropdown: `Click` on the option, its locator built from the value |
| Hover | hover, mouse over, mouseover | `Hover over the "Support" menu.` | `Hover` |
| Focus | focus | `Focus the search box.` | `Focus` |
| Scroll | scroll, scroll to | `Scroll to the "Join our newsletter" heading.` | `Scroll To Element` |
| Upload | upload, upload file | `Upload "resume.pdf" to the Resume field.` | `Upload From Data` (the shared keyword: finds the data file, then `Upload File By Selector`) |
| Wait | wait | `Wait for the "We deliver to Europe" popup to appear.` | `Wait For Elements State    visible` |
| Verify | verify, assert, validate, confirm, ensure, (check that / check whether / check if) | see section 4 | see section 4 |
| Read | read, get, retrieve, fetch, capture, extract | `Read the "price" of the product.` / `Read the page title.` (section 4.3) | `${READ_PRICE}=    Read Price`: `Get Text` (a list: `Get Selected Options`; a checkbox: `Get Checkbox State`; the page: `Get Title` / `Get Url`) |
| Drag | drag, drag and drop | not supported yet - the step becomes a failing keyword | - |

Notes:
- **Check vs Verify**: action `Check` means a checkbox, unless the description starts with "check that",
  "check whether" or "check if" - then it is a Verify.
- **Click words "save" and "submit"** are actions: `Save | Save the form.` clicks the element named.
- **Readonly or disabled elements** are never typed into, clicked or pressed on when they are blocked in every
  recorded scan; the step is reported as not located with that reason.

## 4. Verify: two kinds

The wording decides which check is generated.

| Kind | Write | Generated keyword |
|---|---|---|
| **Value** - the element shows a value | `Verify that the currency is "EUR".` - the value in quotes, or after `is / are / equals / changes to / shows / displays / contains` | `Get Text    <element>    contains    ${currency}` |
| **Visibility** - the element is there | `Verify that the Sign Up button is displayed.` - **no quotes**, and one of `is / are / be / gets / becomes` + `shown / visible / displayed / present`, or `appears` | `Wait For Elements State    <element>    visible` |
| **Page text** - a value, no element found | `Verify that we have EUROPE/EUR text in the page.` - used when no element showing the value is located | `Wait For Elements State    text=${value} >> visible=true >> nth=0    visible` |

A value check is bound to the element showing the value when one is found (strongest). When none is, the value is
checked as **visible text anywhere on the page**: the whole phrase ("EUROPE/EUR", not "EUROPE" or "EUR" alone),
letter case ignored (pages often show text uppercase while the page source has "Europe/EUR"), and the test fails
when it is not shown within the timeout. The generated test notes where the value was seen in the scans, or warns
when it is in none. A page-wide check is weaker: it passes if the text appears anywhere, e.g. in an open list.

The value is read from quotes, or after `is / are / equals / changes to / shows / displays / contains / has / have`;
a trailing place ("in the page") and kind word ("text", "message") are dropped.

Examples:

| Step | Result |
|---|---|
| `Verify Stay in touch! popup overlay.` | rejected: the keyword name copies the step (rule 2.6) |
| `Verify that the Stay in touch popup is displayed.` | visibility check on the popup |
| `Verify that the "Stay in touch!" popup is displayed.` | value check: the popup's text contains "Stay in touch!" (a quote makes it a value check - stricter) |
| `Verify that the header country selector shows "EUROPE/EUR".` | value check on the header selector |
| `Verify that we have EUROPE/EUR text in the page.` | value "EUROPE/EUR"; bound to the element showing it if found, else a page-wide text check |
| `Verify that the displayed currency changes to USD.` | value check, value "USD" (after "changes to") |

### 4.1 Steps about the page itself

A Wait or Verify step about the page, not an element on it, is checked on the page. The page is found in the
recorded scans by its recorder label, title or URL path; a page in no scan is not located (fix in scan).

| Step | Check generated |
|---|---|
| `Wait for the Checkout page to load.` / `Wait until the checkout page is loaded.` / `Verify that the user is navigated to the Checkout page.` / `Verify the Home page is displayed.` | `Wait For Load State    load` and `Get Title    contains    <recorded title of that page>` (the URL path when the page has no title) |
| `Wait for the page to load.` (no page named) | `Wait For Load State    load` |
| `Wait for the dashboard to load.` (no page word) | as above, but only when no element named "dashboard" is found and a recorded page matches |
| `Verify the page title is "Secure Checkout".` | `Get Title    contains    ${title}` |
| `Verify that the URL contains "/checkout".` | `Get Url    contains    ${url}` |

Limits: pages sharing one title (e.g. popups over the Home page) are not told apart by the title check; name an
element of the state for that. "ends with" / "starts with" are checked as "contains".

### 4.2 Expected results

Expected results are checked without rewording them; the test case file is only read (the pipeline works on a
copy, `generated/<test>/test_case.expanded.json`). In the generated test an added check is numbered after its step:
`Step 7.1 (expected result 5)`.

| How the result is placed | Example | Check |
|---|---|---|
| a step's own `expected` field | `{"step": 3, ..., "expected": "Country popup opens"}` | after step 3 |
| "Step n:" prefix | `"Step 4: the currency is EUR."` | after step 4 |
| shares words with a step (in list order) | `"Stay in touch popup is displayed"` -> step 4 | after that step |
| shares words with no step | `"Home page gets loaded."` | after the last step before the next placed result; **soft**: a failure is a warning, not a failed test (in Robot Framework `Run Keyword And Warn On Failure`; a soft check in the other frameworks), shown as `run warning` in the summary |

- A result already checked by its step (a Verify / Wait on the same thing) adds nothing.
- An added check that cannot be located with evidence stays a comment; it never fails the test.
- Added checks are named by code (the model sees only your steps); one checking the same thing as one of your
  Verify steps reuses its keyword.

### 4.3 Read: a value from the screen into a variable

A Read step takes what the screen shows at run time (a price, an order number, the currency) and stores it in a
test variable named after the keyword: `Read Price` stores it in `${READ_PRICE}` (`${READ_PRICE_STEP_7}` when the
name is already used, e.g. a second read of the price). The step has no value of its own and checks nothing; follow
it with a Verify when the value must be proved.

| Write | Reads |
|---|---|
| `Read the "price" of the product.` | the element the price is shown in, beside a product |
| `Read the subtotal.` | an amount whose label next to it says "Subtotal" |
| `Read the selected country in the country dropdown.` | the chosen option of the list |
| `Read the page title.` / `Read the current URL.` | the page itself |

- **The quote names what is read, not its text**: a price element shows "$36.00", so `"price"` is found in what
  the element *is* - its class (`tile-pricing`), id, name, or, for an element showing only a number, the label next
  to it. Word forms count as the same word ("price", "prices", "pricing"). Such a quote is never test data, even
  between `||` markers (`Read the displayed currency is ||EUR||` reads the currency).
- **Where**: the words after the quote or after in / on / from / below ... (`of the product`, `in the order
  summary`) must be around the element - its section, its container's class or id, the text next to it.
- **For one item**: name the item with its kind right before it - `Read the "price" of the product ||Trail Runner Model Y||`
  (or `the product "Trail Runner Model Y"`). The item is test data (the keyword's argument, `Read Price    ${PRODUCT}`)
  and need not be crawled: the element is found by another item of the kind, and its selector anchored on the item
  (`[data-product-name="..."] a.tile-pricing`) takes the argument. An element with no selector anchored on an item
  of that kind is not located for such a step.
- **Using the value later**: in a Verify or Enter step, write `... read in step <n>` where the value goes:
  `Verify that the bag total is the price read in step 4.`, `Enter the order number read in step 9 in the search
  field.` The step's keyword gets `${READ_PRICE}` (the value step 4 stored) as its argument; the element is found by
  the step's other words. A step number that is not an earlier Read step is warned about in the generated test, and
  the phrase is used as written.
- The value must be in the crawl's scans: a plain-text value the scanner did not record (for example a product
  page's own price, today) is not located, and the step's keyword fails with that reason.

### 4.4 Other checks: not shown, state, count, number, attribute

Besides "shows a value" and "is shown", a Verify step can check these. The element is found by the words left
when the check's own words are taken out ("Verify the order total is greater than 100" finds the order total).
Every check is built for every supported framework (Playwright TypeScript, JavaScript and Python; Robot Framework).

| Check | Write | What the test checks |
|---|---|---|
| **Not shown** | `Verify the error message is not displayed.` / `Verify that no error is shown.` / `... disappears` | the element is hidden or gone |
| **Value not shown** | `Verify the status is not "Pending".` / `Verify the message does not contain "failed".` | the element's text does not contain the value; with no element showing it in the scans, the value is shown nowhere on the page |
| **Enabled / disabled** | `Verify the Save button is disabled.` / `... is enabled` / `... is greyed out` | the element's state |
| **Checked / unchecked** | `Verify the Remember me box is checked.` / `... is not checked` / `... is unticked` | the box's state |
| **Count** | `Verify the results table shows 3 rows.` / `Verify at least 2 items are listed.` / `... between 2 and 5 items` | how many: a table, list or select counts its rows / items / options; any other element counts the elements like it |
| **Number** | `Verify the order total is greater than 100.` / `... is at most 50` / `... is between 10 and 20` | the first number the element shows ("Total: $1,250.50" is 1250.50), compared |
| **Attribute** | `Verify the Email field has placeholder "you@example.com".` / `Verify the href of the Help link contains "/help".` / `Verify the data-state attribute of the panel is "open".` | the attribute's value is, or contains, the quoted value |

Rules:

- A count or a number is written as digits, outside quotes. A count names what it counts after the number
  ("3 rows", "2 open orders"); without a comparison word it is exact. "The first 2 rows" names rows, it counts none.
- Comparison words: greater / more / higher than, above, over (">"); at least, no less than (">="); less / fewer /
  lower than, below, under ("<"); at most, no more than, up to ("<="); exactly; between ... and ....
- An attribute is named with the word "attribute" (or "property") beside it, or is one the catalog knows
  (placeholder, href, src, alt, aria-label, aria-expanded ...). Its value is the quoted text after it, else the
  step's data. "contains" / "includes" between the name and the value checks part of the value.
- A negation must be about the value: in `Verify the total is shown when the form is not saved` with the value
  given as data, the "not" may be about something else, and the step is reported as not automated.
- The words are lists in `agent/src/action_catalog.json` (`verify_states`, `verify_checks`); a project's settings
  add its own words to any list.

## 5. Icon buttons and elements without text

An icon (x, hamburger, cart) has no visible text; its label is its accessible name (`aria-label`, `title`), for
example "Close". Quote that name and say where it is, without quoting the container:

- `Click the "Close" button in the Stay in touch popup.` - works
- `Click on the x (close) button in the popup overlay.` - weak: "x" is not on the element
- `Click the "Close" button in the "Stay in touch!" popup.` - fails: both quotes must be on the button

## 6. Naming an element by its place or neighbour

When the element's own label is not unique ("Close", "Submit"), add where it is. The words before the place
phrase must match the element; the words after it must match its surroundings - its section heading, its parent
box (class / id) or the text recorded next to it. A quote after the phrase is the neighbour's label.

| Phrase | Example |
|---|---|
| in / inside / within / on / under / from the ... | `Click the "Close" button in the subscription popup.` |
| next to / near / beside / adjacent to | `Click the "close" button next to "STAY IN TOUCH".` |
| above / below / beneath / underneath / left of / right of | `Click the "Sign Up" button below "Get a welcome offer on your first order".` |

Limits:
- The scan records only the text closest to an element and its section heading; a neighbour further away is not
  known. Name the closest text or the section heading.
- "Above / left of ..." are matched as "near"; the direction itself is not checked.
- A position on the page ("at the top right of the page") is not supported yet.

## 7. When a step fails in the pipeline

Every failure names the step and says where to fix it: **test case** (the wording), **scan** (a page state
not recorded) or **pipeline** (the model, or an unsupported action). The orchestrator prints it under the
test, and `run_summary.json` lists it per test.

### 7.1 The plan stage failed

The model's plan is validated per step; the stage fails when no attempt (of 3) is valid.

- Console: `plan: BLOCKING step 7 failed in 3 attempt(s) - fix in ...`
- `generated/<test>/capability_plan.errors.json`: per step, the attempts it failed in, every error, cause and
  suggestion. **A blocking step (failed in every attempt) is the one that stopped the plan**; a step failing
  in only some attempts is the model varying, not the wording.
- `generated/<test>/logs/plan.log`: the full model answers' errors per attempt.
- The earlier `capability_plan.json` is removed, so no later stage uses a stale plan.

| Error | Fix in | Cause / fix |
|---|---|---|
| `capability ... contains the test value` | pipeline | the model kept the value in the keyword name; a quoted value is easier for it to separate |
| `capability ... is the step text copied` | test case | a check that is only "Verify + element"; add "that ... is displayed" (rule 2.6). A step that acts on one control (`Click "Sign in"`) may be named by its text |
| `capability ... does not name what the step acts on` | pipeline | wrong mapping by the model; rerun |
| `steps a and b ... share capability` | pipeline | the model merged two operations; rerun |

### 7.2 A step was not located (locate stage)

- Console: `step 6: fix in test case - the step names no element ...` with evidence and suggestion.
- `run_report.json` -> `steps[].diagnosis`, `step_plan.json` -> `steps[].diagnosis` (with near misses and the
  model's unverified guess), and the comment above the step in the generated test.

| Cause | Fix in | How it is detected |
|---|---|---|
| action is not an action word | test case | not in `action_catalog.json` |
| the step has no value | test case | Enter / Upload / Select with no data found |
| the step names no element | test case | no element word left |
| the page the step names is not in the scans | scan | a page step (section 4.1) whose page matches no recorded label, title or URL |
| likely typo | test case | a word / quote is on no element, but a recorded word / text is close ("contnue" -> "continue") |
| quoted text is not on the element named | test case | the element has the words but not the quote |
| element cannot take the action | test case | e.g. Click on a heading, Enter into a button |
| words spread over different elements | test case | every word is recorded, no element has enough of them |
| element is not in the scans | scan | words on no recorded element, nothing close |
| value / option is on no recorded element | scan | Verify / Select value in no scan (or a typo when close text exists) |
| element only before the previous step's state | scan | the order of scans puts it earlier |
| element blocked in every recorded state | scan | readonly / disabled in all scans |
| model call failed / passed over a valid element / unsupported action | pipeline | ERROR status, Drag |

Limits: a typo is found only when the misspelt word is close to a recorded word (80% alike, 4+ letters); a
completely different word reads as "not in the scans".

## 8. Test data: products, sizes and other values that change

A value the test acts on that is **data** - a product, a size, a colour, a search result - need not have been
crawled: the pipeline finds its element from another item of the same kind (another product tile, another size
button) and the generated keyword takes the value as its argument (`Click Product    Trail Runner Model X`).
A **label** is fixed on-screen text naming the element (`"Add to Cart"`, `"we deliver to Europe"`): it must be in the
crawl and the keyword clicks that element.

How a quoted value is decided (`agent/src/test_data.py`; every decision and its reason is in
`generated/<test>/data_review.json`):

| Rule | Example | Decision |
|---|---|---|
| marked between `\|\|` | `Click on the product \|\|Trail Runner Model X\|\|` | data |
| the value of a Type / Select / Verify step | `Type "Running Shoes" in the search field` | data (as before) |
| the step names a data kind | `Click on the size "Small"` | data |
| the crawl shows it as one of several similar items in the page content | `Click on "Sample Product Four"` (a product tile) | data |
| the crawl shows it as one element, or in a menu / header / footer | `Click on "Add to Cart"`, `Click on "Support"` | label |

- **Name the kind next to a data value** that may not be crawled: `the product ||...||`, `the size "..."`. The kind
  is how an item standing for it is found; a marked value with no kind is found only if it was crawled.
- Kinds and the words that find them on the page: `agent/src/test_data.json` (`data_kinds`: product, size,
  colour, width, quantity, result); an application adds its own in its crawl config (`data_kinds`, same shape).
- The marker is `||` by default; change it in `agent/src/test_data.json` (`"marker": "||"`, or
  `{"open": "[[", "close": "]]"}`).
- **Correcting a decision**: write `data_decisions.json` next to the test case:
  `{"decisions": [{"step": 11, "value": "Sample Product Four", "data": false}]}` - it wins over every other rule.
- A data value must still be on the page at run time: a product further down a list that loads while scrolling
  may not be found.
