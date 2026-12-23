# Rules for Claude in this repository

Read `AGENTS.md` first: its rules (environment, code style, files never to edit, testing, commits) apply to Claude
too. The rules below add to it. Each one was set by the product owner; follow it even when a shortcut looks easier.

## Product

- **Name:** always "BayOne VALIQE" / "VALIQE" in capitals, everywhere (portal, docs, decks, code strings). Never "ValiQE".
- **Never update the user's test cases.** Not the files, not scratch copies used as a fix. When a step fails, fix the
  agent generically so the step works as written. Writing advice (agent/TEST_CASE_GUIDE.md) may be offered, never
  applied to their files.
- **No numbers in page names** ("Captured Detailed 9", "Product Listing 2"). Join an existing page type, else name the
  page from its title, heading or URL path; resolve a clash with a word, never a numeric suffix.
- **Learn, don't hardcode.** Do not add rules fitted to today's failures of one application. When a stage keeps
  needing the same Claude fix, propose a learning path (verified fixes become examples the local model retrieves),
  measured by replaying past builds. Findings from a few test cases are not a baseline.
- **Framework-neutral pipeline.** Build, publish and run only in the project's framework language; never generate
  another language first and convert. Robot Framework must not be needed for a Playwright project. Framework
  differences live in `agent/src/framework_maps/*.json`, not in code. Page Object Model: page methods -> flows (one
  page each) -> tests.
- **Recorder reuse:** copy only the needed recorder files (as `agent/src/scan_page/`) and drive them from
  Playwright; never load the whole recorder extension or service.
- **Generated scripts stay readable:** one comment line per step. Warnings, evidence and notes go to the build
  report, not the script.

## Documents and decks

- **Generic:** no examples, values, page names or run figures from the current application or its test cases in
  owner documents, design docs or decks. Use neutral illustrations ("front end -> core system -> back office").
  The only exception is a slide clearly labelled as a proof point for that client.
- **Business decks:** describe outcomes in plain words, not feature names or "test cases".

## Working with the owner

- **"Plan first" means a functional plan:** who uses it, what they see and can do, rules, admin options, stages, how
  it will be checked. No file names, modules or code. Keep technical design in your own notes.
- **Evaluations measure quality and cost,** not pass/fail: per stage, how well steps were understood, placed and
  reused, plus model calls, tokens and seconds (local model and Claude). Same settings for both runs.
- **Report outcomes faithfully:** paste the real output of tests and runs; say plainly what was not run or not
  verified.

## Shared test environments

- **Applications under test (the demo bank, staging sites) are shared** with other sessions and test runs. Unless the
  task says writes are allowed: crawl and test read-only, never reset demo data, never change configuration,
  approvals or money. Say before running anything that writes.
- **Servers others use** (the VALIQE portal on 8767, the Scenario Builder on 8780): do not click write actions in
  browser tests against them, and do not restart them without saying so.

## Parallel sessions

- **Several Claude sessions work on this repository at once.** Develop in your own git worktree and branch;
  merge back through a commit the owner asked for. In a shared checkout, commit only your own changes.
- **Secrets:** credentials live only in git-ignored `*.secrets.json` / `.env` files. Usernames and other non-secret
  values go in the config itself (a secret value is hidden in everything the crawler writes).
