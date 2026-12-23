---
name: valiqe-test-code
description: How BayOne VALIQE turns test cases into framework code (page methods, flows, tests) and how to change, fix, review or republish that generated code without breaking other tests. Use before editing or reviewing a generated script, page file, locator file or data file in a framework's Apps/<app> folder; before fixing a failing generated test; before republishing one test; before changing a shared page method; and before changing the generator itself (publish engine, framework maps, prompts). Covers Playwright TypeScript, JavaScript and Python, pytest and Robot Framework.
---

# VALIQE test code: how it is generated and how to change it

VALIQE generates test code; people and Claude sessions repair, review and extend it. This skill keeps both in
step: change code the way the next build will keep, and fix causes in the generator rather than patching output.

Read the repository's `CLAUDE.md` and `AGENTS.md` first; their rules come before this file. This file does not
restate the generator's rules: where a rule lives in code or a framework map, it points there. If this file and
the code disagree, the code is right and this file needs an update.

## 1. What a build produces

A test case becomes code in **one language only**: the framework's own. Nothing is written in another language
and converted. The language-free **test model** (`agent/src/test_model.py`) is written into the framework by the
**publish engine** (`agent/src/publish_engine.py`), using the framework's **map**
(`agent/src/framework_maps/<framework>.json`).

The code has three levels (Page Object Model):

| Level | What it is | Rule |
|---|---|---|
| Page methods | One action on one page (enter, click, verify, read) | One method per action body on a page; the same body under another name *is* that method |
| Flows | Several methods of **one** page called in order (fill a form, sign in) | A flow never calls another page's methods |
| Tests | The test case's steps calling flows and methods, with their data | One comment line per step; data by column name |

Where the files go is the map's `"files"` block, not a fixed path. As a guide:

| Framework | Page methods and flows | Tests |
|---|---|---|
| Playwright TypeScript | `Apps/<app>/playwright-ts/pages/methods/<Page>.ts` | `.../tests/<test>.spec.ts` |
| Playwright JavaScript | `Apps/<app>/playwright-js/pages/methods/<Page>.js` | `.../tests/<test>.spec.js` |
| Playwright Python / pytest | `Apps/<app>/playwright-py/pages/<page>.py` | `.../tests/test_<test>.py` |
| Robot Framework | `Apps/<app>/Pages/Resources/<Page>.resource` | `Apps/<app>/Tests/generated/<test>.robot` |

Shared by every framework of an application:

- `Apps/<app>/Pages/locators/<Page>.locators.json`: the page's elements. One name per selector. A data value
  inside a selector is a `{{parameter}}`.
- `Apps/<app>/Data/<test>.xlsx`: the test's data (sheet "Data"). It belongs to the testers once written. A build
  keeps its values and only adds a column the test now needs.
- Records the engine keeps next to them. Never edit these by hand:
  - `.generated.json`: what it wrote, each file's digest, and, under `"//methods"`, a digest of every method and of
    the lines between methods;
  - `.generated-names.json`: the names given to locators and methods, so the same element or body keeps its name
    from build to build;
  - `.generated-data.json`: the data values it wrote.
- `<framework>/.agent/removed/<time>/`: where a file the engine replaced or no longer publishes is moved. Nothing
  is deleted outright.

### The build stages, and where to fix what

The build runs: Enrich test cases → Identify pages → Clean the states → Build element pool → Plan steps → Find
elements → Assign pages → **Write code** → **Publish** → Run test (`agent/src/orchestrator.py`, `STAGES`).

When generated code is wrong, find the stage that made it wrong and fix that, generically:

| What is wrong in the code | Where the cause usually is |
|---|---|
| The wrong element, or a selector that breaks | Find elements (the element pool, the locate prompts), or the locator file |
| The right element, but the wrong action expression for it | The map's `"actions"` (per element kind) |
| A step placed on the wrong page, or a flow spanning pages | Assign pages |
| A step missing, merged or split wrongly | Plan steps (its prompts in `agent/src/prompts/`) |
| Names that are odd, change between builds, or carry numbers | `clash_words.py` and `.generated-names.json` |
| Helper behaviour (waits, checks, reporting) | The runtime the map's `"runtime"` block copies (`script_support/`) |
| Header, imports, step comments, tags, hooks | The map's `"language"`, `"files"`, `"tags"` and `"hooks"`, and the engine's writers |

**Learn, don't hardcode.** No rule fitted to one application's text, URL or selector goes into pipeline code.
Application specifics go in configuration. When the same repair keeps being needed, propose a learning path:
verified fixes become examples the model retrieves, measured by replaying past builds.

## 2. Writing rules for generated code

These hold for code the engine writes and for anything written or repaired by hand:

1. **Page Object Model, three levels.** Tests call flows and methods; flows call one page's methods; methods act on
   that page's locators.
2. **One comment line per step**, the test case's own step text (the map's `"step_comment"`). Warnings, evidence and
   notes go to the build report, never into the script.
3. **Data by name, never by value.** A step reads its values from the test's data row by column name. No literal
   test values in steps or methods. Values live in `Data/<test>.xlsx`.
4. **No secrets anywhere in code.** Credentials come from the environment's secrets (git-ignored files, given to the
   run as variables). Never print them.
5. **Reuse before adding.** Before writing a new method, look for one on that page with the same body. The same
   action is the same method.
6. **Names are words.** Page, method, locator and flow names come from titles, headings, labels and paths. A clash
   is settled with a word of what differs, never a number.
7. **Existing names are kept.** Don't rename a published method, locator or flow. Other tests call it, and the
   engine records it.
8. **A step's label is an interface.** In a script step such as `step(page, "<n>", "<label>", ...)`, a scenario reads
   the value of a Read step by its label, with the first verb removed. Renaming the label breaks the scenarios that
   link to it.
9. **Tags, hooks and fixtures come from the map**, not from hand-written code in one test.

## 3. Changing generated code

### First choice: fix the cause, then rebuild

Most wrong code is a wrong earlier stage (see the table above). Fix the stage, then build the test again.

**Never fix by editing the user's test case.** Test cases are the user's: not the files, and not a scratch copy
used as a fix. Writing advice may be offered (`agent/TEST_CASE_GUIDE.md`), never applied to their files.

### When a hand edit is needed

The engine keeps a person's edits **method by method** (`agent/src/method_merge.py`, using the map's `"method"`
block). On the next publish:

- a method you changed is kept exactly as you wrote it; every other method is written from the new build;
- a method you added is kept;
- a kept method the build no longer generates stays, and is flagged;
- a method you renamed is kept, and the generated one is written under its old name too;
- a method you deleted is written again;
- lines outside methods (header, imports) that you changed are kept, and flagged if the build changed them too.

So:

- **Edit inside a method's body.** That is the edit the engine keeps cleanly.
- **Avoid edits to the header and imports.** They are kept, but they collide with the build's own changes.
- **A file the engine never wrote is never touched.** A hand-written helper file is safe from builds.
- **Close generated scripts in your editor before a build publishes,** or turn auto-save off for the framework
  folder. An editor holding an empty or old copy can save it over the published file. The build then repairs the
  file and warns, and the editor's local history (the Timeline view) restores it.

### Changing a shared page method

A page method may be called by many tests. Before changing one:

1. **Find every caller.** Search the framework's tests and flows for the method's name. Also search the scenario
   files that link to the tests, if a step label changes.
2. **Choose the least disruptive form:**
   - **An extra input:** add it as **optional, with a default that does exactly what the method did before**.
     Existing calls stay valid and nothing else changes.
   - **A change every caller must take:** update each caller's **call line** to the new form, and list those tests
     so they are re-run.
   - **A caller you cannot update safely** (it has no value for the new input, or it was edited by hand): change
     nothing in it, and report it: "These tests use `<method>` and may need an update: ..."
   - **Different behaviour for this test only** (a different element, a different check): write a **new method** with
     its own word name, and leave the shared one alone.
3. **A new data input** goes in as a column of that test's data file only. Existing values are never overwritten.

## 4. Republishing one test

The publisher writes the test models into the framework:

```
python agent/src/framework_publisher.py --app <app> --generated <generated folder> --suite <suite> \
    --test <test> --apps <framework>/Apps --targets <the framework's own target>
```

- **`--targets`**: give the framework's own target, such as `playwright-ts`. A framework has one.
- **`--test`**: the build's test. It writes:
  - that test's script and data file;
  - in the shared page and locator files, only the methods, flows and locators it calls.

  Every other test's files and methods stay byte-identical, even when their last published model is older. Other
  tests' models are still read, so names stay as published.
- **A shared method or flow this test changes:**
  - an added argument goes after the published ones, optional, with a default (empty or off), so existing calls
    stay valid and untouched;
  - a change every caller must take rewrites only those callers' call lines, and the build report says
    "Caller updated: <test>: <file>";
  - a caller edited by hand, or one that cannot be updated safely, is left alone, and the report says "These tests
    use <method> and may need an update: <test> (why)";
  - different behaviour for this test only becomes a new method with a word name;
  - a published method, flow or locator name holding a counter an older build gave gives way to its word name, in
    a one-test and a full publish alike: the files and callers that use it are written with the new name, a caller
    edited by hand is left and listed, and the rename is recorded so it is never undone ("Method name changed: ",
    "Flow name changed: ", "Locator renamed: "); a flow's switch named after a renamed method keeps its place. A method name a clash word made gives way the same way to the step's own name once no
    published method holds that. No other name is renamed.
- **The build review's "What the publish wrote"** lists the files written, the callers updated and the tests to
  look at.
- **What only the test's earlier build used:** a one-test publish refreshes a page file's "Tests:" header note,
  and withdraws the methods, locators and pages only the test's earlier build used, to `.agent/removed/<time>/`
  (one edited by hand stays and is listed). Nothing is withdrawn while a test the application holds has no model
  this publish can read.
- **A full publish** (no `--test`) rewrites every file and removes methods and pages no model uses any more.
  Check it as in section 5.
- **A locator entry a method edited by hand still uses** stays in every publish, one-test and full alike, also
  when its page has no model any more; the method is listed ("These methods were edited by hand and use locator").
- **`--discard-edits`**: only for a file that is broken, such as one with a missing header or a cut-short body. The
  person's file is moved to `.agent/removed/<time>/` first, and everything is written again.
- **`--reset-data`**: rewrites the data file and loses the testers' values. Use it only when the owner asks.

From the portal, the same publish is the build's Publish stage. Publishes into one framework take turns (one
publish lock covers UI builds, API builds and edits). After a publish, each script must read back whole and parse,
or the build stops and names the file.

## 5. Checks after any change

Paste the real output of each check. Say plainly what was not run.

1. **The file is complete:** header, imports, and the test or class body are all there.
2. **The runner finds it** (nothing runs against the application):
   - Playwright: `npx playwright test --list <spec file>`, and for TypeScript also `npx tsc --noEmit`, because the
     list does not type-check and a wrong argument count passes it
   - pytest: `python -m pytest --collect-only -q <test file>`
   - Robot: `robot --dryrun <test file>`
3. **Nothing else changed by surprise.** Compare the framework's other files with before the change (git diff, or
   the publisher's list of written files). Every changed file should have a reason.
4. **Callers still read.** For a shared-method change, list the callers again, all on the new form or listed as
   needing an update.
5. **Scenarios still link.** If any step label or test changed, run the scenario's pre-run check.
6. **Run the test** only where writes to the application are allowed. Applications under test and the portals
   others use are shared. Say before running anything that writes.

## 6. Never

- Edit the user's test cases, or a copy of them, as a fix.
- Put test values, secrets or application-specific selectors into pipeline code.
- Give a name a numeric suffix to settle a clash.
- Edit the engine's records (`.generated*.json`) by hand.
- Rename a published method, locator or step label without updating and listing every caller.
- Generate code in another language and convert it.
- Edit the protected files named in `AGENTS.md` and `CLAUDE.md`.
- Implement the same rule twice. If something here needs code, it goes in one shared place, and this file points to
  it.
