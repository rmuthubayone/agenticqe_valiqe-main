// Shell: navigation, application card, environment, quick-start dialogs, jobs tray,
// export, theme and the hash router (#/<section>/<item>[/<rest>]).

import { api, esc, pill, ago, when, duration, toast, dialog, confirmDialog, errorText, storage, scope, forApp, leaveGuard, access, watchPermissions, can, approvalsHome, gate, $, $$,
  messages, dialogOpen, focusHeading, hashQuery, setHashQuery, scenarioOnly } from "./ui.js";
import { icon, drawIcons } from "./icons.js";
import { NAV, host, HIDDEN_PRI, findItem, sidebarNav, permOf, landingRoute, personaHides } from "./nav.js";
import { initSearch } from "./search.js";
import { gettingStarted, pathFinished, guideHidden } from "./views/start.js";
import { setFailedResults } from "./failedwords.js";
import { startForm, submitJob, gateStart, KIND_ROUTE, KIND_WORD, jobLink, setJobKinds, renderJobDetail } from "./views/jobs.js";
import * as build from "./views/build.js";
import * as exec from "./views/exec.js";
import * as admin from "./views/admin.js";
import { portfolio } from "./views/portfolio.js";
import { appmap } from "./views/appmap.js";
import { completenessPage } from "./views/completeness.js";
import { testCases, duplicates } from "./views/testcases.js";
import * as elements from "./views/elements.js";
import * as discovery from "./views/discovery.js";
import * as insights from "./views/insights.js";
import * as keywords from "./views/keywords.js";
import * as e2e from "./views/e2e.js";
import { dashboardPage as e2eDashboard } from "./views/e2edash.js";
import { usage } from "./views/usage.js";
import { costs } from "./views/costs.js";
import { sapSpy } from "./views/sapspy.js";
import * as command from "./views/command.js";
import * as health from "./views/health.js";
import * as quality from "./views/quality.js";
import { approvals } from "./views/approvals.js";
import * as fwviews from "./views/frameworks.js";
import { signInScreen, resetScreen, mfaScreen, userBadge, usersAdmin, passwordScreen, noProject, localProjects, localNoticeSwitch } from "./views/users.js";
import { projectsAdmin, projectSettings } from "./views/projects.js";
import { rolesAdmin } from "./views/roles.js";
import { notificationsAdmin } from "./views/notifications.js";
import { accessGuide } from "./views/guide.js";
import { jobsPage } from "./views/jobs.js";
import { live, startLive, taskDone } from "./live.js";
import { startJobNotices } from "./jobnotice.js";
import { jobPill } from "./views/jobshared.js";

// A scenario run (job kind e2e) opened from the jobs tray or the activity list.
function e2eJob(page, id) {
  page.innerHTML = `<p class="noprint"><a href="#/asb/runs">← Scenario runs</a></p><div data-p></div><div data-d></div>`;
  const stopProgress = e2e.followRun($("[data-p]", page), id, { console: false });     // the steps, as a build's stages
  const stopDetail = renderJobDetail($("[data-d]", page), id);
  return () => { stopProgress(); stopDetail(); };
}

const BRAND = "BayOne VALIQE";
drawIcons();          // the top bar's and the jobs tray's icons (index.html)

const PRINT = new URLSearchParams(location.search).get("print") === "1";
if (PRINT) document.body.classList.add("print");

const ctx = { apps: [], projects: [], environments: {}, app: storage("qeip.app"), env: storage("qeip.env") || null, card: null, poll: 2 };
let cleanup = null;
let routeToken = 0;
// The screen has loaded its data: for the PDF export and the screen tests, which wait for html[data-ready="1"]
// (a selector: the page's content policy refuses script evaluated from a string).
function ready(done) {
  window.__qeipReady = done;
  document.documentElement.dataset.ready = done ? "1" : "0";
}

const VIEWS = {
  "cc/portfolio": (page) => portfolio(page, ctx),
  "cc/alerts": (page) => command.alerts(page, ctx),
  "exec/flaky": (page) => quality.flaky(page, ctx),
  "exec/suites": (page, rest) => fwviews.suiteRuns(page, ctx, rest),
  "exec/approvals": (page) => approvals(page),
  "admin/frameworks": (page) => fwviews.frameworksAdmin(page, ctx),
  "admin/users": (page) => usersAdmin(page, ctx),
  "admin/projects": (page, rest, parts) => projectsAdmin(page, ctx, rest, parts),
  "admin/roles": (page) => rolesAdmin(page),
  "admin/project": (page, rest) => projectSettings(page, ctx, rest),
  "admin/notifications": (page) => notificationsAdmin(page),
  "ins/telemetry": (page) => quality.telemetry(page, ctx),
  "ins/reports": (page) => quality.reports(page, ctx),
  "cc/activity": (page) => command.activity(page, ctx),
  "disc/health": (page, rest) => health.crawlHealth(page, ctx, rest),
  "disc/config": (page) => health.crawlConfig(page, ctx),
  "disc/map": (page, rest) => appmap(page, ctx, rest),
  "disc/coverage": (page) => completenessPage(page, ctx),
  "disc/elements": (page, rest) => elements.catalog(page, ctx, rest),
  "disc/recorder": (page, rest) => discovery.recorder(page, ctx, rest),
  "disc/scan": (page, rest) => discovery.scans(page, ctx, rest),
  "disc/sapspy": (page) => sapSpy(page),
  "ins/appkpi": (page, rest) => insights.appKpis(page, ctx, rest),
  "ins/feed": (page) => insights.feedPage(page, ctx),
  "disc/crawl": (page, rest) => jobsPage(page, "crawl", ctx, { title: "Crawl jobs", sub: "Discover the application: pages, states and transitions. A crawl runs beside builds and runs.", rest,
    links: '<a class="btn" href="#/disc/config">Crawl configuration →</a>' }),
  "build/cases": (page, rest) => testCases(page, ctx, rest),
  "build/dupes": (page) => duplicates(page, ctx),
  "asb/keywords": (page, rest) => keywords.catalog(page, ctx, rest),
  // "job/<id>": a run of a single-framework script from before ARC-26 (that screen is gone; its runs still open here)
  "asb/scenario": (page, rest, parts) => (rest && rest.startsWith("job/") ? jobDetailPage(page, rest.slice(4), "#/asb/scenario", "Scenarios")
    : e2e.withProject(page, () => e2e.scenarios(page, ctx, rest, parts))),
  "asb/fields": (page) => e2e.withProject(page, () => e2e.fieldsPage(page)),
  "asb/runs": (page, rest) => (rest && rest.startsWith("job/") ? e2eJob(page, rest.slice(4)) : e2e.withProject(page, () => e2e.runsPage(page, rest))),
  "asb/dupscen": (page) => e2e.withProject(page, () => e2e.duplicatesPage(page)),
  "config/myfw": (page) => e2e.withProject(page, () => e2e.myFrameworksPage(page)),
  "asb/dash": (page) => e2e.withProject(page, () => e2eDashboard(page)),
  "asb/usage": (page) => usage(page, ctx),
  "build/builds": (page, rest, parts) => build.builds(page, ctx, rest, parts),
  "build/data": (page, rest) => build.testData(page, ctx, rest),
  "exec/runs": (page, rest) => exec.runs(page, ctx, rest),
  "exec/results": (page, rest) => exec.results(page, ctx, rest),
  "exec/triage": (page, rest) => exec.triage(page, ctx, rest),
  "exec/env": (page) => exec.readiness(page, ctx),
  "admin/apps": (page, rest) => admin.apps(page, ctx, rest),
  "admin/agents": (page, rest) => admin.agents(page, ctx, rest),
  "admin/models": (page, rest) => rest ? jobDetailPage(page, rest, "#/admin/models", "Models") : admin.models(page, ctx),
  "admin/costs": (page) => costs(page),
  "admin/audit": (page) => admin.audit(page, ctx),
  "admin/settings": (page) => admin.settings(page, ctx),
};

function jobDetailPage(page, id, back, label) {
  page.innerHTML = `<p class="noprint"><a href="${back}">← ${esc(label)}</a></p><div data-d></div>`;
  return renderJobDetail($("[data-d]", page), id);
}

// ---------------- context ----------------

async function loadContext(background = false) {
  const q = new URLSearchParams();
  if (ctx.app) q.set("app", ctx.app);
  if (ctx.env) q.set("env", ctx.env);
  const c = await api(`/api/context?${q}`, { background });
  Object.assign(ctx, { apps: c.apps, environments: c.environments, app: c.app, env: c.env, card: c.card, poll: c.poll_seconds || 2 });
  scope.app = ctx.app;
  renderCard();
  renderEnv();
  $("#jobCount").textContent = c.active_jobs;
  return c;
}

function renderCard() {
  const card = $("#appcard");
  const c = ctx.card || {};
  const line = (label, j) => `<div class="row"><span>${label}</span><span>${j ? `${esc(j.status)} · ${esc(ago(j.at))}` : "never"}</span></div>`;
  // while the path to a first result is not finished, the card links to the guide that shows the next step
  const lines = `${line("Last crawl", c.crawl)}${line("Last build", c.build)}${line("Last run", c.run)}`
    + (pathFinished(ctx) ? "" : '<div class="row"><a href="#/start">Getting started: the next step →</a></div>');
  // The list is drawn again only when its applications or the chosen one changed (BUG-32): a refresh while a
  // job runs never closes it under the person's hand
  const key = JSON.stringify([ctx.apps.map((a) => [a.app, a.title]), ctx.app]);
  if (card.dataset.key === key && $("#appSelect")) { $("[data-lines]", card).innerHTML = lines; return; }
  card.dataset.key = key;
  card.innerHTML = `<div class="lbl">Active application</div>
    <select id="appSelect" aria-label="Application">${ctx.apps.map((a) => `<option value="${esc(a.app)}" ${a.app === ctx.app ? "selected" : ""}>${esc(a.title || a.app)}</option>`).join("") || "<option>none</option>"}</select>
    <div data-lines>${lines}</div>`;
  $("#appSelect").addEventListener("change", (e) => {
    ctx.app = e.target.value; ctx.env = null; storage("qeip.app", ctx.app);
    loadContext().then(() => route()).catch(failed);
  });
}

// A call that fails after the person changed the application or environment says so, and any other failure nobody
// caught is shown too, never lost in the console (BUG-86)
function failed(e) { toast(errorText(e), "bad"); console.error(e); }
window.addEventListener("unhandledrejection", (ev) => { failed(ev.reason); });

function renderEnv() {
  const sel = $("#envSelect");
  const envs = ctx.environments[ctx.app] || [];
  const html = envs.map((e) => `<option ${e.name === ctx.env ? "selected" : ""}>${esc(e.name)}</option>`).join("") || "<option>default</option>";
  if (sel.dataset.html === html) return;          // unchanged: the open list stays as it is (BUG-32)
  sel.dataset.html = html;
  sel.innerHTML = html;
}

$("#envSelect").addEventListener("change", (e) => { ctx.env = e.target.value; storage("qeip.env", ctx.env); loadContext().then(() => route()).catch(failed); });

// ---------------- navigation ----------------

// the signed-in person holds a persona in the project in use
const hasPersona = () => !!(access.user && access.user.persona);

function renderNav(secId, itemId) {
  const closed = JSON.parse(storage("qeip.closed") || "[]");
  $("#nav").innerHTML = sidebarNav(can, hasPersona()).map((s) => {
    const open = !closed.includes(s.id);
    return `<div class="sec ${open ? "" : "closed"} ${s.id === secId ? "cur" : ""}" data-sec="${s.id}">
      <button aria-expanded="${open}" aria-controls="nav-${s.id}"><span class="nico">${icon(s.id)}</span><span class="nm">${esc(s.name)}</span><span class="chev">${icon("chevron")}</span></button>
      <ul id="nav-${s.id}">${s.items.map((i) => {
        const on = s.id === secId && i.id === itemId;
        return `<li><a href="#/${s.id}/${i.id}" class="${on ? "on" : ""} ${i.built ? "" : "planned"}"${on ? ' aria-current="page"' : ""}>
        <span>${esc(i.name)}</span>${i.built ? "" : '<span class="pri">Coming</span>'}</a></li>`;
      }).join("")}</ul></div>`;
  }).join("");
  $$(".sec>button").forEach((b) => b.addEventListener("click", () => {
    const sec = b.parentElement; sec.classList.toggle("closed");
    b.setAttribute("aria-expanded", String(!sec.classList.contains("closed")));
    const ids = $$(".sec.closed").map((x) => x.dataset.sec);
    storage("qeip.closed", JSON.stringify(ids));
  }));
}

function placeholder(page, sec, item) {
  page.innerHTML = `<div class="ph"><span class="pri" style="font-size:12px">Coming</span>
    <h1>${esc(item.name)}</h1><div>${esc(sec.name)}</div><p>${esc(item.about || "")}</p>
    <ul>${(item.will || []).map((w) => `<li>${esc(w)}</li>`).join("")}</ul>
    <p class="small">Not built yet. ${item.link ? `<a href="${item.link}">Go to the screen that covers it today →</a>` : ""}</p>
    ${item.ledger ? `<p><a href="#/admin/audit">See the outcome ledger that already collects this data →</a></p>` : ""}</div>`;
}

let shownHash = null;

// The first screen: the first one in the sidebar the person's role opens (BUG-31).
function firstScreen() {
  for (const s of sidebarNav(can, hasPersona())) {
    const item = s.items.find((i) => i.built && (!permOf(s, i) || can(permOf(s, i))));
    if (item) return `#/${s.id}/${item.id}`;
  }
  return "#/build/builds";
}

// The screen of an address without one: the getting-started guide while the path to a first result is not
// finished (unless the person chose not to open it first), else the first screen.
function homeScreen() {
  const landing = landingRoute(can);       // a role that builds nothing lands where its permissions lead
  if (landing) return landing;
  return !pathFinished(ctx) && !guideHidden() ? "#/start" : firstScreen();
}

function decoded(text) {
  try { return decodeURIComponent(text); } catch (e) { return text; }      // a stray % in the address (BUG-33)
}

// An address read once (BUG-88): every segment decoded here and nowhere else, so an id holding an encoded
// "/", "?" or "%" reaches the screen intact. `rest` is the tail after the item as one decoded string (an
// id that is the whole tail); `parts` are its segments, each decoded, for a screen with sub-addresses.
// Screens that are gone, and where their old addresses go: [address pattern, target (a function of the match)].
// Solution KPIs (SOL-B): its measures are on the Build trend. Automation assets (NEW-153): the nearest screen is
// Test cases. My work (NEW-165): the runs. Locator health & self-healing (NEW-155): the Locators tab of Crawl
// health and locators.
const RETIRED = [
  [/^#\/ins\/solkpi(?:[/?]|$)/, () => "#/build/builds/trend"],
  [/^#\/build\/assets(?:[/?]|$)/, () => "#/build/cases"],
  [/^#\/exec\/mine(?:[/?]|$)/, () => "#/exec/runs"],
  [/^#\/build\/heal(?:\/([^?]*))?(?:\?(.*))?$/, (m) => `#/disc/health/locators${m[1] ? `/${m[1]}` : ""}${m[2] ? `?${m[2]}` : ""}`],
];
function retiredTarget(hash) {
  for (const [pattern, to] of RETIRED) { const m = pattern.exec(hash); if (m) return to(m); }
  return null;
}

function parseHash(hash) {
  const q = hash.indexOf("?");
  const path = (q < 0 ? hash : hash.slice(0, q)).slice(2);
  const [secId, itemId, ...parts] = path.split("/").map(decoded);
  return { secId, itemId, parts, rest: parts.join("/") || null, query: new URLSearchParams(q < 0 ? "" : hash.slice(q + 1)) };
}

// The addresses that are not menu screens, in one table with the menu's own (VIEWS): each draws from the
// address read above. "early": opened before sign-in (see the session check), never drawn by route().
const SPECIAL = {
  file: { name: "File", view: (page, r) => fileView(page, r.query.get("path")) },
  help: { name: "Help", view: (page) => helpView(page) },
  start: { name: "Getting started", view: (page) => gettingStarted(page, ctx) },
  reset: { name: "Reset password", early: true, open: (r) => resetScreen(r.itemId) },
};

// The screen is drawn: a tab named in the address (?tab=) is chosen, and after a move to another screen
// the focus goes to its heading (a screen reader says where the person is; Tab goes on from there).
function shown(page, token, { moved = false } = {}) {
  if (token !== routeToken) return;
  const tab = hashQuery().get("tab");
  const bars = $$(".tabs", page).filter((b) => b.querySelector(":scope > a[data-tab]"));
  if (tab && bars.length === 1) {
    const a = bars[0].querySelector(`:scope > a[data-tab="${CSS.escape(tab)}"]`);
    if (a && !a.classList.contains("on")) a.click();
  }
  if (moved && !dialogOpen()) focusHeading(page);
  ready(true);
}

async function route({ moved = false } = {}) {
  // A screen with unsaved work may keep the person on it: the address goes back to that screen.
  if (leaveGuard.check && !(await leaveGuard.check())) {
    if (shownHash !== null && location.hash !== shownHash) history.replaceState(null, "", shownHash);
    return;
  }
  // no screen in the address: the first one, written there (a list's state can then be kept after it: ?q=)
  if (!location.hash || location.hash === "#/") history.replaceState(null, "", homeScreen());
  // a retired screen's address goes to the screen that took over (RETIRED)
  const movedTo = retiredTarget(location.hash);
  if (movedTo) history.replaceState(null, "", movedTo);
  shownHash = location.hash;
  const token = ++routeToken;
  if (cleanup) { try { cleanup(); } catch (e) { /* ignore */ } cleanup = null; }
  ready(false);
  menu(false);
  const hash = location.hash;
  const r = parseHash(hash);
  const { secId, itemId, rest, parts } = r;
  // Each visit draws into a box of its own: a screen left before it finished loading writes into its old,
  // detached box, never over the screen shown now (and its listeners go with that box).
  const page = document.createElement("div");
  page.className = "view";
  $("#page").replaceChildren(page);
  page.innerHTML = `<span class="spin" role="status" aria-label="Loading"></span>`;
  const special = Object.hasOwn(SPECIAL, secId) ? SPECIAL[secId] : null;
  if (special && !special.early) {
    renderNav(); $("#crumb").innerHTML = `<b>${esc(special.name)}</b>`; document.title = `${special.name} · ${BRAND}`;
    try { await special.view(page, r); } catch (e) { if (token === routeToken) page.innerHTML = `<div class="note bad">Could not load this screen: ${esc(errorText(e))}</div>`; }
    shown(page, token, { moved }); return;
  }
  const found = findItem(secId, itemId);
  if (!found) {          // an address of no screen: said, never another screen instead (BUG-33)
    renderNav();
    $("#crumb").innerHTML = "<b>Not found</b>";
    page.innerHTML = `<h1>Screen not found</h1><div class="note">There is no screen at <code>${esc(decoded(hash))}</code>.
      <a href="${firstScreen()}">Go to the first screen</a> or choose one in the menu.</div>`;
    shown(page, token, { moved });
    return;
  }
  const { sec, item } = found;
  // A screen opened from inside another (inside: its id) lights that one in the sidebar and the breadcrumb.
  const parent = item.inside && sec.items.find((i) => i.id === item.inside);
  renderNav(sec.id, parent ? parent.id : item.id);
  const appName = (ctx.apps.find((a) => a.app === ctx.app) || {}).title || ctx.app || "";
  $("#crumb").innerHTML = `${esc(appName)} / ${esc(sec.name)} / ${parent ? `<a href="#/${sec.id}/${parent.id}">${esc(parent.name)}</a> / ` : ""}<b>${esc(item.name)}</b>${rest ? ` / ${esc(rest)}` : ""}`;
  $("#crumb").title = $("#crumb").textContent;          // the whole path when the bar cuts it short
  document.title = `${item.name} · ${BRAND}`;
  const view = VIEWS[`${sec.id}/${item.id}`];
  const need = permOf(sec, item);
  if (need && !can(need)) {      // the server refuses it anyway: say so instead of a screen of errors
    page.innerHTML = `<h1>${esc(item.name)}</h1><div class="note">Your role in ${esc((access.user && access.user.project_name) || "this project")}
      does not open this screen (it needs “${esc(access.labels[need] || (need === "platform" ? "platform administrator" : need))}”).</div>`;
    shown(page, token, { moved });
    return;
  }
  if (personaHides(item, hasPersona())) {      // left out of the side bar for a persona's users: not opened by its address either
    page.innerHTML = `<h1>${esc(item.name)}</h1><div class="note">This screen is not for a persona's users (your persona: ${esc(access.user.persona)}).</div>`;
    shown(page, token, { moved });
    return;
  }
  try {
    if (!view) placeholder(page, sec, item);
    else {
      const res = await view(page, rest, parts);
      if (token !== routeToken) { if (typeof res === "function") res(); return; }
      if (typeof res === "function") cleanup = res;
    }
  } catch (e) {
    if (token !== routeToken) return;      // a screen left before it loaded: its error is not the current screen's
    page.innerHTML = `<div class="note bad">Could not load this screen: ${esc(errorText(e))}</div>`;
  }
  shown(page, token, { moved });
}

// A list wrote its filter into the address (ui.js setHashQuery): that is the screen shown now.
document.addEventListener("qeip:hash-replaced", () => { shownHash = location.hash; });

// A tab chosen on a screen with one row of tabs is kept in the address (?tab=), for Back and a shared link.
$("#page").addEventListener("click", (e) => {
  const a = e.target.closest(".tabs > a[data-tab]");
  if (!a) return;
  const bars = $$(".tabs", $("#page")).filter((b) => b.querySelector(":scope > a[data-tab]"));
  if (bars.length === 1) setHashQuery({ tab: a.dataset.tab });
});

// ---------------- file viewer / help ----------------

async function fileView(page, path) {
  try {
    const f = await api(`/api/file?path=${encodeURIComponent(path || "")}`);
    const text = f.suffix === ".json" ? (() => { try { return JSON.stringify(JSON.parse(f.text), null, 2); } catch (e) { return f.text; } })() : f.text;
    page.innerHTML = `<p class="noprint"><a href="#" data-back>← Back</a></p><h1 style="word-break:break-all">${esc(f.path)}</h1>
      <p class="sub">${esc(when(f.modified))}${f.truncated ? " · shown up to 2 MB" : ""}${f.suffix === ".html" ? ` · <a href="/api/raw?path=${encodeURIComponent(f.path)}" target="_blank" rel="noopener">open as page</a>` : ""}</p>
      <pre class="file">${esc(text)}</pre>`;
    $("[data-back]", page).addEventListener("click", (e) => { e.preventDefault(); history.back(); });
  } catch (e) { page.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
}

function helpView(page) {
  page.innerHTML = `<h1>Help</h1><p class="sub">How VALIQE works</p>
    <div class="note"><a href="#/start">Getting started</a>: the path from a project and an application to the first test results, with the next step to take.</div>
    <div class="card"><h2>Three kinds of job</h2><ul>
      <li><b>Crawl</b> explores the application as a tester would and records its pages, what each page can show (its states) and how the pages lead to each other.</li>
      <li><b>Build</b> (a build) turns your test cases into automated tests in your project's framework, using what the crawl found.
        When the build succeeds, a run of the new tests follows by itself (unless you chose to stop the build earlier).</li>
      <li><b>Run tests</b> runs the built tests and records each step's result, with a screenshot where a step failed.</li></ul>
      <p>Builds and runs wait for each other, because they use the same test files; a crawl can run at the same time. Every job keeps its log and its results: open it from <b>Jobs</b> in the top bar.</p></div>
    <div class="card"><h2>Settings</h2><p>Administration › Agent configuration holds the settings of crawls, builds and runs, each with its default.
      A change applies to the next job you start; a job already running keeps the settings it started with.</p></div>
    <div class="card"><h2>Where the numbers come from</h2><p>Every number on these screens comes from a file a job wrote, and the audit log keeps where it came from. A value that is missing is shown as “—”, never estimated.
      Passwords and other secrets are only ever shown as present or missing.</p></div>
    <div class="card"><h2>Finding your way</h2><ul>
      <li>A menu item marked <span class="pri">Coming</span> is not built yet: it opens a short description of what it will do.</li>
      <li>A table sorts by a click on a column heading (again for the other way). The filter, sort and tab of a list are kept in the address: Back, and a link you share, show the list the same way.</li>
      <li>Messages in the top bar lists this visit's messages; an error stays on screen until you close it.</li>
      <li>Search in the top bar finds screens, applications, test cases and jobs: press / (or Ctrl+K) to go there, Up and Down to choose, Enter to open.</li>
      <li>Keyboard: the first Tab offers “Skip to the screen”; Esc closes a dialog, the Jobs list or the menu; Left and Right move between tabs.</li></ul></div>
    <h2 style="margin-top:24px">Access: sign-in, projects and roles</h2><div data-guide><span class="spin"></span></div>`;
  accessGuide(page.querySelector("[data-guide]"));
}

// ---------------- quick start dialogs ----------------

$$("[data-quick]").forEach((b) => b.addEventListener("click", async () => {
  const kind = b.dataset.quick;
  const titles = { crawl: "Start a crawl", build: "New build", run: "Run tests" };
  const d = dialog(`<h2>${titles[kind]}</h2><div data-f><span class="spin"></span></div>
    <div class="toolbar" style="margin-top:12px"><button class="btn primary" data-go>Start</button><button class="btn" data-close>Cancel</button>
    <a class="right small" href="${KIND_ROUTE[kind]}" data-close>Open ${kind} jobs</a></div>`, { wide: true });
  try {
    const form = await startForm(kind, ctx);
    const box = d.el.querySelector("[data-f]");
    box.innerHTML = form.html; form.bind(box);
    // a build or run starts with at least one test ticked (NEW-120)
    const go = d.el.querySelector("[data-go]");
    gateStart(form, box, go);
    d.el.querySelector("[data-go]").addEventListener("click", async () => {
      try {
        const body = form.collect(box);
        if (form.confirm && !(await form.confirm())) return;
        const ids = await submitJob(kind, body);
        d.close(); location.hash = ids.length ? `${KIND_ROUTE[kind]}/${ids[0]}` : approvalsHome();
      } catch (e) { toast(errorText(e), "bad"); }
    });
  } catch (e) { d.el.querySelector("[data-f]").innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
}));

// ---------------- jobs tray ----------------

async function renderTray() {
  const jobs = await api(forApp("/api/jobs?limit=15"));
  // drawn again every few seconds while a job runs: the focus stays on the job's link or Stop button
  const had = $("#trayJobs").contains(document.activeElement) ? document.activeElement : null;
  const hadSel = had && (had.dataset.cancel ? `[data-cancel="${CSS.escape(had.dataset.cancel)}"]` : had.getAttribute("href") ? `a[href="${CSS.escape(had.getAttribute("href"))}"]` : null);
  $("#trayJobs").innerHTML = jobs.map((j) => {
    const active = j.status === "QUEUED" || j.status === "RUNNING";
    return `<div class="job"><div class="h"><a href="${esc(jobLink(j.kind, j.id))}"><b>${esc(j.title || j.kind)}</b></a>${jobPill(j)}</div>
      <div class="small muted">${esc(when(j.created_at))} · ${esc(duration(j.started_at, j.ended_at))}</div>
      ${active ? `<button class="btn sm danger" data-cancel="${esc(j.id)}" data-title="${esc(j.title || j.kind)}" style="margin-top:6px">Stop</button>` : ""}</div>`;
  }).join("") || `<div class="empty">No jobs yet.</div>`;
  if (hadSel) { const again = $(hadSel, $("#trayJobs")); if (again) again.focus(); else $("#trayClose").focus(); }
  $$("[data-cancel]", $("#trayJobs")).forEach((b) => b.addEventListener("click", async () => {
    if (!(await confirmDialog(`Stop ${b.dataset.title}? What it has done so far is kept; it does not go on.`, "Stop the job",
      { danger: true, cancelLabel: "Keep it running" }))) return;
    try { await api(`/api/jobs/${b.dataset.cancel}/cancel`, { method: "POST" }); toast("Stopping…"); renderTray(); } catch (e) { toast(errorText(e), "bad"); }
  }));
}
function tray(open, { focus = true } = {}) {
  $("#tray").classList.toggle("open", open);
  $("#trayBtn").setAttribute("aria-expanded", String(open));
  if (open) { renderTray(); if (focus) $("#trayClose").focus(); } else if (focus) $("#trayBtn").focus();
}
$("#trayBtn").addEventListener("click", () => tray(!$("#tray").classList.contains("open")));
$("#trayClose").addEventListener("click", () => tray(false));
document.addEventListener("qeip:jobs-changed", () => { loadContext(); renderTray(); });
document.addEventListener("qeip:context-changed", () => loadContext());

// ---------------- recent messages ----------------

let unseen = 0;
let errorsOnly = true;
function drawMessages() {
  const count = $("#msgCount");
  count.hidden = !unseen;
  count.textContent = unseen;
  $("#msgBtn").setAttribute("aria-label", unseen ? `Recent messages, ${unseen} new error${unseen === 1 ? "" : "s"}` : "Recent messages");
  if ($("#msgMenu").hidden) return;
  // the session's error history (FEA-13): errors first - time, screen, message - and every message on request
  const shown = errorsOnly ? messages.filter((m) => m.kind === "bad") : messages;
  $("#msgMenu").innerHTML = `<div class="toolbar"><h2 style="margin:0">Messages</h2>
      <label class="check small"><input type="checkbox" data-errors-only ${errorsOnly ? "checked" : ""}> Errors only</label>
      ${messages.length ? '<button class="btn sm right" data-clear-msgs>Clear</button>' : ""}</div>
    ${shown.length ? `<ul class="msglist">${shown.map((m) => `<li class="${esc(m.kind)}"><span>${esc(m.text)}</span><span class="small muted nowrap">${m.screen ? `${esc(m.screen)} · ` : ""}${esc(when(m.at))}</span></li>`).join("")}</ul>`
      : `<p class="small muted" style="margin:8px 0 0">${errorsOnly ? "No errors" : "No messages"} yet in this visit.</p>`}`;
  const only = $("[data-errors-only]", $("#msgMenu"));
  only.addEventListener("change", () => { errorsOnly = only.checked; drawMessages(); });
  const clear = $("[data-clear-msgs]", $("#msgMenu"));
  if (clear) clear.addEventListener("click", () => { messages.length = 0; drawMessages(); $("#msgBtn").focus(); });
}
function messagesMenu(open) {
  $("#msgMenu").hidden = !open;
  $("#msgBtn").setAttribute("aria-expanded", String(open));
  if (open) unseen = 0;
  drawMessages();
}
document.addEventListener("qeip:message", (e) => { if (e.detail.kind === "bad" && $("#msgMenu").hidden) unseen += 1; drawMessages(); });
$("#msgBtn").addEventListener("click", () => messagesMenu($("#msgMenu").hidden));
document.addEventListener("click", (e) => { if (!$("#msgMenu").hidden && e.target.isConnected && !e.target.closest("#msgBtn,#msgMenu")) messagesMenu(false); });

// ---------------- the menu on a narrow screen: behind a Menu button ----------------

function menu(open) {
  document.querySelector(".app").classList.toggle("menu-open", open);
  $("#menuBtn").setAttribute("aria-expanded", String(open));
}
$("#menuBtn").addEventListener("click", () => {
  const open = !document.querySelector(".app").classList.contains("menu-open");
  menu(open);
  if (open) { const first = $("#sidenav select, #sidenav a, #sidenav button"); if (first) first.focus(); }
});

// ---------------- search in the top bar ----------------
// Screens and applications are known here; test cases and jobs of the active application are asked for once
// a search starts, and kept a short while (a search a keystroke does not ask the server each time).

const SEARCH_KEEP_MS = 30000;
let searchData = { at: 0, app: null, tests: [], jobs: [] };

async function searchLists() {
  if (Date.now() - searchData.at < SEARCH_KEEP_MS && searchData.app === ctx.app) return searchData;
  const [tests, jobs] = await Promise.all([
    can("build.view") ? api(forApp("/api/testcases")).then((d) => d.tests || []).catch(() => []) : [],
    api(forApp("/api/jobs?limit=100")).catch(() => [])]);
  searchData = { at: Date.now(), app: ctx.app, tests, jobs };
  return searchData;
}

// FEA-10: what the server finds for the words, across the projects the person may open, grouped. A result of
// another project switches to that project first; one of another application makes it the active one.
async function serverResults(q) {
  const d = await api(`/api/search?q=${encodeURIComponent(q)}`, { background: true });
  const session = access.user ? access.user.project : null;
  return d.groups.flatMap((g) => g.items.map((i) => {
    const href = i.job_id ? jobLink(i.job_kind, i.job_id) : i.href || "#/";
    return { group: g.group, label: i.label, detail: i.detail, exact: true,
      run: async () => {
        if (i.project && session && i.project !== session) {
          try { await api("/api/session/project", { method: "POST", body: { project: i.project } }); } catch (e) { failed(e); return; }
          if (i.app) storage("qeip.app", i.app);
          location.hash = href.replace(/^#/, "");
          location.reload();
          return;
        }
        if (i.app && i.app !== ctx.app) {
          ctx.app = i.app; ctx.env = null; storage("qeip.app", ctx.app);
          await loadContext().catch(failed);
        }
        location.hash = href.replace(/^#/, "");
      } };
  }));
}

async function searchItems(q = "") {
  const out = [{ group: "Screens", label: "Getting started", detail: "the next step to a first result", href: "#/start" },
    { group: "Screens", label: "Help", detail: "how VALIQE works", href: "#/help" }];
  NAV.filter((s) => !s.hidden).forEach((s) => s.items.forEach((i) => {
    if (!i.built || HIDDEN_PRI.includes(i.pri) || i.hidden || personaHides(i, hasPersona()) || !can(permOf(s, i))) return;
    out.push({ group: "Screens", label: i.name, detail: s.name, href: `#/${s.id}/${i.id}` });
  }));
  ctx.apps.forEach((a) => out.push({ group: "Applications", label: a.title || a.app, detail: a.app === ctx.app ? "the active application" : "make it the active one",
    run: () => {
      if (a.app === ctx.app) return;
      ctx.app = a.app; ctx.env = null; storage("qeip.app", ctx.app);
      loadContext().then(() => route({ moved: true })).catch(failed);
    } }));
  if (String(q).trim().length >= 2) {
    try {
      const found = await serverResults(q);
      return [...out.filter((x) => x.group === "Screens"), ...found];
    } catch (err) { /* the server's search is unavailable: this project's own lists below */ }
  }
  const { tests, jobs } = await searchLists();
  tests.forEach((t) => out.push({ group: "Test cases", label: t.name, detail: t.objective || "", href: `#/build/cases/${encodeURIComponent(t.name)}` }));
  jobs.forEach((j) => { if (KIND_ROUTE[j.kind]) out.push({ group: "Jobs", label: j.title || j.kind, detail: `${KIND_WORD[j.kind]} · ${j.status} · ${when(j.created_at)}`, href: `${KIND_ROUTE[j.kind]}/${j.id}` }); });
  return out;
}

initSearch({ box: $("#gsearch"), items: searchItems, groupOrder: ["Screens", "Applications", "Pages", "Test cases", "Scenarios", "Jobs", "Settings"] });
document.addEventListener("qeip:jobs-changed", () => { searchData.at = 0; });

// ---------------- skip link, Escape ----------------

$("#skipLink").addEventListener("click", (e) => { e.preventDefault(); focusHeading(); });

// Esc closes what is open on top of the screen, the innermost first (a dialog closes itself: ui.js).
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || dialogOpen()) return;
  if (!$("#msgMenu").hidden) { messagesMenu(false); $("#msgBtn").focus(); }
  else if (!$("#exportMenu").hidden) { exportMenu(false); $("#exportBtn").focus(); }
  else if ($("#tray").classList.contains("open")) tray(false);
  else if (document.querySelector(".app.menu-open")) { menu(false); $("#menuBtn").focus(); }
});

// ---------------- export ----------------

const exportMenu = (open) => { $("#exportMenu").hidden = !open; $("#exportBtn").setAttribute("aria-expanded", String(open)); };
$("#exportBtn").addEventListener("click", () => exportMenu($("#exportMenu").hidden));
document.addEventListener("click", (e) => { if (!e.target.closest("#exportBtn,#exportMenu")) exportMenu(false); });
$$("[data-export]").forEach((b) => b.addEventListener("click", async () => {
  exportMenu(false);
  const name = (document.title.split(" · ")[0] || "view").replace(/[^\w-]+/g, "_");
  if (b.dataset.export === "html") {
    const css = await (await fetch("/css/app.css")).text();
    const theme = document.documentElement.dataset.theme || "";
    const html = `<!doctype html><html lang="en" data-theme="${theme}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${esc(document.title)}</title><style>${css}</style></head>
      <body class="print"><main class="page"><p class="muted small">Exported ${esc(when(new Date()))} · ${esc(ctx.app || "")} · ${esc(ctx.env || "")}</p>${$("#page").innerHTML}</main></body></html>`;
    download(new Blob([html], { type: "text/html" }), `${name}.html`);
  } else {
    toast("Rendering PDF…");
    try {
      // printed in the background (ARC-08): the task's end is told by the live stream, else asked for
      const task = await taskDone(await api("/api/export/pdf", { method: "POST", body: { route: location.hash || "#/build/builds" } }));
      if (task.state !== "DONE") throw new Error(task.message || "PDF export failed");
      download(await (await api(task.download)).blob(), `${name}.pdf`);
    } catch (e) { toast(errorText(e), "bad"); }
  }
}));

function download(blob, filename) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob); a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

// ---------------- theme ----------------

$("#themeBtn").addEventListener("click", () => {
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  storage("qeip.theme", root.dataset.theme);
});

// ---------------- start ----------------

async function poll() {
  // a hidden tab asks nothing: it looks again each second, and refreshes once it shows; while the live stream is
  // on, it tells what changed and nothing is asked (polling is its fallback) (ARC-25)
  if (document.hidden || live.on) { setTimeout(poll, 1000); return; }
  try {
    const c = await loadContext(true);
    if ($("#tray").classList.contains("open")) renderTray();
    setTimeout(poll, (c.active_jobs ? ctx.poll : 15) * 1000);
  } catch (e) { setTimeout(poll, 15000); }
}

// the live stream: a job started, ended or changed status - the header's count, the card and the tray again
let liveMissed = false;
function liveRefresh() {
  if (document.hidden) { liveMissed = true; return; }
  liveMissed = false;
  loadContext(true).then(() => { if ($("#tray").classList.contains("open")) renderTray(); }).catch(() => {});
}
document.addEventListener("qeip:live-jobs", (e) => { if (e.detail.moved) liveRefresh(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden && liveMissed) liveRefresh(); });

let signingIn = false;
document.addEventListener("qeip:signin", (e) => { if (!signingIn) { signingIn = true; signInScreen(e.detail === "sign in first" ? "" : e.detail); } });

window.addEventListener("hashchange", () => route({ moved: true }));
api("/api/session").then((s) => {
  setFailedResults(s.failed_results);   // the words that mean a run did not pass: the server's one list
  setJobKinds(s.job_kinds);      // the words and screens of the kinds of job: the server's one table (ACT-A)
  ctx.user = s.user;
  ctx.projects = (s.user ? s.user.projects : s.projects) || [];
  // a password reset link (GAP-25): choose the new password first
  const opened = parseHash(location.hash);
  if (s.auth && Object.hasOwn(SPECIAL, opened.secId) && SPECIAL[opened.secId].early && opened.itemId) { signingIn = true; SPECIAL[opened.secId].open(opened); return; }
  if (s.auth && !s.user) { signingIn = true; signInScreen(); return; }
  access.user = s.user;
  // the application card, the environment, Crawl / Build / Run tests and Export serve the other modules
  document.body.classList.toggle("asb-only", scenarioOnly());
  access.project = s.user ? s.user.project : null;
  access.labels = s.labels || {};
  access.zone = s.zone || null;
  host.windows = !s.host || s.host.windows !== false;     // SAP Automation is left out off Windows
  watchPermissions($("#page"));            // buttons the person's role does not allow are disabled
  gate(document.querySelector("header") || document);      // and the header's Crawl / Build / Run tests
  userBadge($("#userSlot"), s.user);
  if (!s.auth) {        // sign-in off: a project may still be chosen (none: everything, as before)
    const ids = (s.projects || []).map((x) => x.id);
    access.project = ids.includes(storage("qeip.project")) ? storage("qeip.project") : null;
    localProjects($("#userSlot"), s.projects || [], access.project);
    localNoticeSwitch($("#userSlot"));
  }
  // a job the person started or opened ends while they are elsewhere: a notice links to it (FEA-11)
  startJobNotices({ link: (j) => jobLink(j.kind, j.id) });
  if (s.user && s.user.must_change) { passwordScreen(s.user, true); return; }
  if (s.user && s.user.must_mfa) { mfaScreen(s.user, true); return; }     // two-step sign-in required (GAP-25)
  if (s.user && s.user.denied) toast(`You have no access to project ${s.user.denied}: showing ${s.user.project_name || "none"}`, "bad");
  if (s.user && !s.user.project) { noProject($("#page"), s.user); return; }
  return loadContext().then(() => route()).finally(() => { if (!PRINT) { startLive(); setTimeout(poll, ctx.poll * 1000); } });
}).catch((e) => {
  if (e && e.status === 503 && e.detail && e.detail.users) { usersMissingScreen(e.detail.users); return; }
  $("#page").innerHTML = `<div class="note bad">The platform server did not answer: ${esc(errorText(e))}</div>`;
});

// Sign-in is on but the list of users is empty, missing or unreadable (every request answers 503): say what to do (NEW-15).
function usersMissingScreen(kind) {
  const what = kind === "unreadable"
    ? "The list of users (data/users.json) cannot be read, so VALIQE refuses every request until it is restored."
    : "Sign-in is on, but no users are left (data/users.json is empty or missing), so nobody can sign in.";
  $("#page").innerHTML = `<div class="card"><h1>VALIQE cannot let anyone in yet</h1>
    <p>${esc(what)}</p>
    <p>An administrator can fix this on the computer that runs VALIQE:</p>
    <ul><li>restore <code>data/users.json</code> from a backup; or</li>
    <li>${kind === "unreadable" ? "after restoring it, " : ""}create a new first platform administrator by running <code>run_platform.py create-admin NAME</code> there and entering a password when asked.</li></ul>
    <p class="small muted">Then reload this page. Nothing else was changed.</p></div>`;
}

