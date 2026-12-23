// Command Center: application portfolio (4.1.1) - one card per application.

import { api, esc, pill, ago, when, table, storage, $$ } from "../ui.js";
import { nextStepCard } from "./start.js";

// What each field of a card means (shown on hover).
const HELP = {
  health: "The application's test health: FAIL when any test's last result failed, PASS when every test that ran passed, " +
    "NOT RUN when no test has a result yet.",
  active: "The active application is the one the other screens (crawls, builds, runs, KPIs) work on. " +
    "Make active switches to this application.",
  url: "Start URL: where the crawler starts on this application (its crawl config).",
  environments: "Environments of the application (Administration › Applications & environments): " +
    "the base URLs a crawl, build or run can use.",
  built: "Tests built / test cases of this application: a test is built when a build has generated it in the project's " +
    "framework. A test case belongs to an application when its text names one of the application's hosts.",
  passRate: "Tests passed: how many tests passed in their latest run, of the tests run. The step rate (steps passed of steps executed) is shown beside it.",
  runs: "How many of the tests have a result; \"dry runs only\" when every result is from a dry run " +
    "(nothing was clicked on the application).",
  states: "Crawled states: the page states the latest crawl recorded (a page can have several, e.g. a popup open).",
  crawl: "Pages in the latest crawl, and how long ago it ran.",
  routes: "States on test routes: crawled states that at least one built test's route passes through.",
  coverage: "Automation coverage: the states on test routes as a share of all crawled states.",
  tests: "Every test case of this application, whether it is built, and its last result.",
  testCol: "The test case; opens its run results.",
  builtCol: "Whether a build has generated this test in the project's framework.",
  resultCol: "The latest run's result, and whether it was a live or a dry run.",
  whenCol: "When the latest run report was written.",
  activity: "The latest of: a test's run report, a crawl, build or run of this application, its crawl.",
  rebuild: "Tests whose route passes through a page that changed after their last build; they should be built again. " +
    "Open Builds makes this application active and shows its builds.",
  map: "The crawled pages and their states, with screenshots (makes this application active).",
  settings: "Crawl settings, environments and identities of this application.",
};

const tip = (html, help) => `<span class="tip" title="${esc(help)}">${html}</span>`;

export async function portfolio(page, ctx) {
  page.innerHTML = `<h1>Application portfolio</h1><p class="sub">Every application at a glance: crawl, tests, results and coverage</p><span class="spin"></span>`;
  const data = await api("/api/portfolio");
  const noFramework = data.scoped && !data.framework;       // NEW-151: tests are built in the project's chosen framework
  const card = (a) => {
    const t = a.tests;
    const crawl = a.crawl;
    return `<div class="card">
      <div class="toolbar"><h2 style="margin:0">${esc(a.app)}</h2>${tip(pill(a.health === "NO RUNS" ? "NOT_RUN" : a.health), HELP.health)}
        ${a.app === ctx.app ? `<span class="badge over" title="${esc(HELP.active)}">active</span>` : `<button class="btn sm right" data-activate="${esc(a.app)}" title="${esc(HELP.active)}">Make active</button>`}</div>
      <p class="muted small" style="margin:4px 0 10px;word-break:break-all">${tip(esc(a.start_url || ""), HELP.url)} · ${tip(`environments: ${esc(a.environments.join(", "))}`, HELP.environments)}</p>
      <div class="grid g4">
        <div class="kpi"><div class="l">${tip("Tests built", HELP.built)}</div><div class="v" data-built="${esc(a.app)}">${noFramework ? '<span class="small">No framework chosen</span>' : `${t.built} / ${t.total}`}</div></div>
        <div class="kpi"><div class="l">${tip("Tests passed", HELP.passRate)}</div><div class="v">${a.tests_run ? `${a.tests_passed} of ${a.tests_run}` : "—"}</div>
          <div class="small muted">${tip(t.run ? `${esc(a.run_basis)} · step rate ${a.step_pass_rate == null ? "—" : `${a.step_pass_rate}%`}${t.dry_only ? " · dry runs only" : ""}${a.not_run_steps ? ` · ${a.not_run_steps} not run` : ""}` : "no runs yet", HELP.runs)}</div></div>
        <div class="kpi"><div class="l">${tip("Crawled states", HELP.states)}</div><div class="v">${a.states != null ? a.states : "—"}</div>
          <div class="small muted">${tip(crawl ? `${a.pages ?? "?"} pages${a.pages_failed ? `, ${a.pages_failed} failed to load` : ""} · ${ago(crawl.at)}` : "no crawl yet", HELP.crawl)}</div></div>
        <div class="kpi"><div class="l">${tip("States on test routes", HELP.routes)}</div><div class="v">${a.states_on_test_routes}</div>
          <div class="small muted">${tip(a.state_coverage == null ? "—" : `${a.state_coverage}% of crawled states`, HELP.coverage)}</div></div>
      </div>
      ${a.routes_older_crawl && a.routes_older_crawl.note ? `<p class="note warn small" data-older-crawl="${esc(a.app)}" style="margin:10px 0 0">${esc(a.routes_older_crawl.note)}: ${a.routes_older_crawl.tests.map(esc).join(", ")}.</p>` : ""}
      ${(a.needs_rebuild || []).length ? `<p class="note warn small" data-rebuild="${esc(a.app)}" style="margin:10px 0 0">${tip(`<b>${a.needs_rebuild.length}</b> test${a.needs_rebuild.length === 1 ? "" : "s"} need${a.needs_rebuild.length === 1 ? "s" : ""} a rebuild: a page on ${a.needs_rebuild.length === 1 ? "its" : "their"} route changed since the last build.`, HELP.rebuild)}
        <a href="#/build/builds" data-build="${esc(a.app)}">Open Builds</a></p>` : ""}
      <details style="margin-top:10px"><summary class="small" title="${esc(HELP.tests)}">Tests (${t.total})${t.failed ? ` · ${t.failed} failing` : ""}</summary>${table([
        { label: "Test", title: HELP.testCol, html: (r) => `<a href="#/exec/results/${encodeURIComponent(r.test)}">${esc(r.test)}</a>` },
        { label: "Built", title: HELP.builtCol, html: (r) => r.built ? pill("BUILT") : `<span class="badge">${noFramework ? "no framework" : "no"}</span>` },
        { label: "Last result", title: HELP.resultCol, html: (r) => r.result ? `${pill(r.result)} <span class="small muted">${esc(r.mode || "")}</span>` : "—" },
        { label: "When", title: HELP.whenCol, value: (r) => when(r.at) }], a.test_list, { empty: "No test names this application's URL." })}</details>
      <p class="small" style="margin:10px 0 0">${tip(`Last activity ${esc(ago(a.last_activity))}`, HELP.activity)} ·
        <a href="#/disc/map" data-map="${esc(a.app)}" title="${esc(HELP.map)}">Application map</a> · <a href="#/admin/apps/${encodeURIComponent(a.app)}" title="${esc(HELP.settings)}">Settings</a></p>
    </div>`;
  };
  page.innerHTML = `<h1>Application portfolio</h1><p class="sub">Every application at a glance: crawl, tests, results and coverage</p>
    ${noFramework ? `<div class="note warn" data-no-framework>No framework is chosen for this project, so no test counts as built yet. Choose it in <a href="#/admin/frameworks">Settings › Frameworks</a>.</div>` : ""}
    ${nextStepCard(data.apps.find((a) => a.app === ctx.app))}
    ${data.apps.map(card).join("") || '<div class="empty">No applications yet. Add one in <a href="#/admin/apps">Administration › Applications</a>.</div>'}
    ${data.unassigned_tests.length ? `<div class="note warn">Not linked to any application (no URL in the test case matches an application's hosts):
      ${data.unassigned_tests.map(esc).join(", ")}</div>` : ""}
    <p class="muted small">Health: FAIL when any test's last result failed, PASS when all passed, NOT RUN without results.
      Tests belong to an application when their text names one of its hosts. States on test routes = crawled states a test's route passes through.</p>`;
  const activate = (app) => {
    storage("qeip.app", app); storage("qeip.env", "");
    ctx.app = app; ctx.env = null;
    document.dispatchEvent(new CustomEvent("qeip:context-changed"));
  };
  $$("[data-activate]", page).forEach((b) => b.addEventListener("click", () => { activate(b.dataset.activate); setTimeout(() => portfolio(page, ctx), 300); }));
  $$("[data-build]", page).forEach((a) => a.addEventListener("click", () => activate(a.dataset.build)));
  $$("[data-map]", page).forEach((a) => a.addEventListener("click", () => activate(a.dataset.map)));
}
