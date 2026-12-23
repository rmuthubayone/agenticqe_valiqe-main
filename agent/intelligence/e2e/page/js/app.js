// The page of VALIQE's Scenario Builder edition (python -m e2e serve, e.g. a scenario folder's Build Scenarios.cmd;
// qeip/editions.py): navigation, the frameworks card, theme and the hash router (#/<section>[/<rest>]). The screens
// are VALIQE's (agent/intelligence/ui/js/views, served under /shared/) on VALIQE's API - the same Scenario Builder as
// inside full VALIQE. The menu is the edition's screens (GET /api/edition, config/editions.json).

import { api, esc, storage, access, can, watchPermissions, $ } from "/shared/js/ui.js";
import * as scen from "/shared/js/views/e2e.js";
import { dashboardPage } from "/shared/js/views/e2edash.js";
import { signInScreen, passwordScreen, userBadge, usersAdmin, localProjects, localNoticeSwitch } from "/shared/js/views/users.js";
import { rolesAdmin } from "/shared/js/views/roles.js";
import { icon } from "/shared/js/icons.js";          // VALIQE's line icons: one family
import { startLive } from "/shared/js/live.js";
import { startJobNotices } from "/shared/js/jobnotice.js";
import * as admin from "./admin.js";

scen.standalone();

// the edition's screens, as a flat menu: its administration screens are the administrators' (filled in at start)
let NAV = [];
const BRAND = "VALIQE";

function menuOf(screens) {
  return (screens || []).flatMap((s) => (s.items ? s.items.map((i) => ({ ...i, admin: !!s.admin }))
    : [{ ...s, admin: !!s.admin }]));
}

const ctx = { frameworks: [] };
let cleanup = null;

const VIEWS = {
  dashboard: (page) => scen.withProject(page, () => dashboardPage(page)),
  // a folder without frameworks yet: the first-run screen (withProject), not an error (BUG-46)
  scenarios: (page, rest, parts) => scen.withProject(page, () => scen.scenarios(page, ctx, rest, parts)),
  fields: (page) => scen.withProject(page, () => scen.fieldsPage(page)),
  runs: (page, rest) => scen.withProject(page, () => scen.runsPage(page, rest)),
  duplicates: (page) => scen.withProject(page, () => scen.duplicatesPage(page)),
  help: (page) => scen.helpPage(page),
  // where each person keeps the project's frameworks (FEA-15): opened from the sidebar's Frameworks card
  myframeworks: (page) => scen.withProject(page, () => scen.myFrameworksPage(page)),
  frameworks: (page) => admin.frameworksPage(page),
  settings: (page) => admin.settingsPage(page),
  projects: (page) => admin.projectsPage(page),
  users: (page) => usersAdmin(page, ctx, { admin: "Administrator" }),
  roles: (page) => rolesAdmin(page, { areas: ["asb"] }),
  notifications: (page) => admin.notificationsPage(page),
  audit: (page) => admin.auditPage(page),
};

async function loadContext() {
  try {
    const c = await api("/api/e2e/context");
    ctx.frameworks = c.frameworks;
    ctx.testDataFormat = c.test_data_format;
    $("#fwcard").innerHTML = `<div class="lbl">Frameworks</div>${c.frameworks.map((f) => `<div class="row" title="${esc(f.path)}">
      <span>${esc(f.name)}</span><span>${f.place === "missing" ? '<b class="bad-text">not set up</b>'
        : f.found ? (f.place === "mine" ? "your copy" : "found") : '<b class="bad-text">not found</b>'}</span></div>`).join("")}
      <div class="small" style="margin-top:6px"><a href="#/myframeworks">My frameworks</a></div>`;
  } catch (e) {
    $("#fwcard").innerHTML = e.detail && e.detail.project === "frameworks"
      ? `<div class="lbl">Frameworks</div><div class="small">None yet${can("platform") ? ': <a href="#/frameworks">add one</a>' : ""}</div>`
      : `<div class="lbl">Frameworks</div><div class="bad-text small">${esc(e.message)}</div>`;
  }
}

// Sign-in off (no administrator yet): everything, as before; Users is where the first administrator is made.
// Help is not a menu screen: the top bar's button opens it.
const shown = () => NAV.filter((n) => !n.admin || can("platform"));
const reachable = (id) => id === "help" || id === "myframeworks" || shown().some((n) => n.id === id);

// two groups: the daily work, then administration (administrators only)
function renderNav(current) {
  const item = (n) => `<li><a href="#/${n.id}" class="${n.id === current ? "on" : ""}"${n.id === current ? ' aria-current="page"' : ""}>
    <span class="nico">${icon(n.icon || n.id)}</span><span>${esc(n.name)}</span></a></li>`;
  const group = (title, items) => (items.length ? `<div class="sec"><div class="sechead">${title}</div><ul>${items.map(item).join("")}</ul></div>` : "");
  $("#nav").innerHTML = group("Automation Scenario Builder", shown().filter((n) => !n.admin)) + group("Administration", shown().filter((n) => n.admin));
}

// An address read once, as the portal's router does (BUG-88): each segment decoded here and nowhere else; the views
// take the decoded parts (a scenario name holding "/" or "%" is one part).
function decoded(text) {
  try { return decodeURIComponent(text); } catch (e) { return text; }      // a stray % in the address
}

async function route() {
  if (cleanup) { try { cleanup(); } catch (e) { /* the view is gone */ } cleanup = null; }
  const [section, ...rest] = (location.hash.replace(/^#\/?/, "").split("?")[0] || "scenarios").split("/").map(decoded);
  const id = VIEWS[section] && reachable(section) ? section : "scenarios";
  renderNav(id);
  // the crumb names the open scenario: Scenarios › <name>
  const open = id === "scenarios" && rest.length ? rest[0] : null;
  $("#crumb").innerHTML = open
    ? `<a href="#/scenarios">Scenarios</a> › <b>${esc(open)}</b>`
    : `<b>${esc((NAV.find((n) => n.id === id) || { name: id === "myframeworks" ? "My frameworks" : "Help" }).name)}</b>`;
  const page = $("#page");
  page.innerHTML = '<span class="spin"></span>';
  try {
    const result = await VIEWS[id](page, rest.length ? rest.join("/") : null, rest);
    if (typeof result === "function") cleanup = result;
  } catch (e) {
    page.innerHTML = `<div class="card"><div class="note bad">${esc(e.message || e)}</div></div>`;
  }
  window.scrollTo(0, 0);
}

$("#themeBtn").addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme === "dark"
    || (!document.documentElement.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "light" : "dark";
  storage("e2e.theme", document.documentElement.dataset.theme);
});

window.addEventListener("hashchange", route);
document.addEventListener("e2e:frameworks-changed", loadContext);     // the sidebar card after a save
let signingIn = false;          // several calls may be refused at once: one sign-in screen
document.addEventListener("qeip:signin", (e) => {
  if (!signingIn) { signingIn = true; signInScreen(e.detail === "sign in first" ? "" : e.detail, BRAND); }
});
Promise.all([api("/api/session"), api("/api/edition")]).then(([s, edition]) => {
  NAV = menuOf(edition.screens);
  if (s.auth && !s.user) { signingIn = true; signInScreen("", BRAND); return; }
  access.user = s.user;
  access.project = s.user ? s.user.project : null;      // every call names the project chosen (X-QEIP-Project)
  access.labels = s.labels || {};
  ctx.user = s.user;
  userBadge($("#userSlot"), s.user);                    // signed in: the person's projects to switch between
  if (!s.auth) {        // sign-in off: the project to work in is this browser's choice
    const ids = (s.projects || []).map((x) => x.id);
    access.project = ids.includes(storage("qeip.project")) ? storage("qeip.project") : null;
    localProjects($("#userSlot"), s.projects || [], access.project);
    localNoticeSwitch($("#userSlot"));
  }
  // a run the person started or opened ends while they are elsewhere: a notice links to that run (FEA-11)
  startJobNotices({ link: (j) => `#/runs/${encodeURIComponent(j.id)}` });
  if (s.user && s.user.must_change) { passwordScreen(s.user, true); return; }
  watchPermissions($("#page"));          // buttons the person's role does not allow are disabled
  // the live stream tells the screens when a run moves (FEA-14); without it they ask every few seconds as before
  return loadContext().then(route).finally(startLive);
}).catch((e) => { $("#page").innerHTML = `<div class="note bad">The builder did not answer: ${esc(e.message || e)}</div>`; });
