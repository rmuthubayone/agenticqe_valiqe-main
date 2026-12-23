# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

In priority order (owner, 2026-11-09):

1. **Automation engineers** - hands-on, long sessions: crawl an application, build tests from test cases, repair and re-run them, triage failures, edit test data and keywords.
2. **QE leads and managers** - follow builds and runs and KPIs, and decide what ships.
3. **Client UAT testers** - run and read tests and their results; less familiar with the pipeline's internals.
4. **Platform admins** - set up applications, environments, identities, frameworks, agents, users and roles.

## Product Purpose

BayOne VALIQE is the local control plane of an agent-powered quality engineering pipeline: AI agents perform and orchestrate the end-to-end QE lifecycle. The portal starts and follows the agents' work - discover (crawl), build (test cases into tests in the team's framework), run and repair, self-heal - and shows its results, so engineers spend their time deciding, not wiring.

Success: an engineer can take a test case to a passing, readable test in the team's own framework (Playwright TypeScript, JavaScript or Python, or Robot Framework with the Browser library), and see at any point what the agents did, why, and what needs a person.

## Positioning

The agents write into the team's own framework projects (their layout, their page and keyword code, their data sheets), never a proprietary format; every agent decision is shown with its evidence and can be undone; models run locally, with Claude as a supervisor that checks and fixes each stage.

## Operating Context

- Runs on the engineer's own machine (127.0.0.1), or installed once on a shared machine or server for a team, with
  PostgreSQL and sign-in (`deploy/setup.ps1`, `docs/DEPLOYMENT.md`); starts local processes (crawler, orchestrator,
  test runs) on the machine it runs on.
- Work is long-running jobs (crawl, build, run) followed live through logs, stage strips and step results.
- Works across several framework projects in one workspace, of any supported framework; one is active, a build names the one it publishes into.
- Dense, data-heavy screens: tables of tests, steps, keywords, locators, findings; side-by-side comparisons; forms for agent settings.

## Capabilities and Constraints

- Sections: Command Center, Application Discovery, Automation Build, Execution, Automation Scenario Builder, Administration, Configuration (My frameworks). Insights and Business Process Intelligence are kept out of the menu until they are complete.
- Vanilla JS single-page app, no build step; Python standard-library server; light and dark themes.
- Writes outside its own folder only when a person saves, always with a backup and an audit row.
- Sign-in, per-project roles and projects as workspaces are part of the platform; see `docs/ADMIN_GUIDE.md`.

## Brand Commitments

- Name on screen: **BayOne VALIQE** (owner, 2026-11-09). Tagline: "Agent-Powered Assurance".
- Visual system: the **BayOne Purpl** design system is binding (see DESIGN.md); other design guidance applies only within it.
- Voice: plain, exact, short; says what happened and what to do next; no marketing tone inside the tool.

## Evidence on Hand

- Product docs: `agent/intelligence/README.md`, `agent/intelligence/design/DESIGN.md` (the original work plan is archived in `docs/archive/WORKPLAN.md`).
- No customer testimonials, benchmarks or client names may be shown or invented in the product or its docs.

## Product Principles

1. The engineer's framework is the product's output: readable tests, few comments, the team's own conventions.
2. Show the evidence: every agent decision carries why it was made, and a person can undo it.
3. A person decides; agents propose and fix within checked limits.
4. Dense but calm: many facts on screen, one clear next action.
5. Generic: no screen, doc or example depends on one client application.

## Accessibility & Inclusion

WCAG 2.2 AA (owner, 2026-11-09): contrast, full keyboard use with visible focus, labelled controls and screen-reader names, no information by colour alone, respects reduced motion.
