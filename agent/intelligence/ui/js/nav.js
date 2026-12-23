// Navigation: the platform's sections and sub-features, in the order people use them: look, discover, build, run, then the rest.
// built: true when the screen exists; otherwise a placeholder says what it will hold.
// pri is the plan's own (which items the menu leaves out: HIDDEN_PRI); they are never shown.

export const NAV = [
  { id: "cc", name: "Command Center", items: [
    { id: "portfolio", name: "Application portfolio", pri: "P1", built: true },
    { id: "alerts", name: "Application Alerts", pri: "P2", built: true },
    { id: "activity", name: "Recent agent activity", pri: "P1", built: true },
  ] },
  { id: "disc", name: "Application Discovery", items: [
    { id: "crawl", name: "Crawl jobs", pri: "MVP", built: true },
    { id: "map", name: "Application map", pri: "P1", built: true },
    { id: "coverage", name: "Crawl completeness", pri: "P1", built: true, inside: "map" },
    { id: "flows", name: "Flow explorer", pri: "Later",
      about: "Interactive state graph of the application.", will: ["Click a state: screenshot, elements, tests that touch it"] },
    { id: "elements", name: "Element catalog", pri: "P1", built: true },
    { id: "health", name: "Crawl health and locators", pri: "P2", built: true },
    { id: "config", name: "Crawl configuration", pri: "P1", built: true, inside: "crawl" },
    { id: "recorder", name: "Recorder", pri: "P1", built: true },
    { id: "scan", name: "Scan one page", pri: "P1", built: true },
    { id: "sapspy", name: "SAP Automation", pri: "P1", built: true, perm: "disc.sap", windowsOnly: true },
  ] },
  { id: "build", name: "Automation Build", items: [
    { id: "cases", name: "Test cases", pri: "P1", built: true },
    { id: "builds", name: "Builds", pri: "MVP", built: true },
    { id: "data", name: "Test data", pri: "P1", built: true },
    { id: "dupes", name: "Duplicate tests", pri: "P1", built: true },
  ] },
  { id: "exec", name: "Execution", items: [
    { id: "runs", name: "Runs", pri: "MVP", built: true },
    { id: "results", name: "Results", pri: "P1", built: true },
    { id: "triage", name: "Failure triage", pri: "P1", built: true },
    { id: "env", name: "Local readiness", pri: "P1", built: true },
    { id: "suites", name: "Suite runs", pri: "P1", built: true, hidden: true },
    { id: "approvals", name: "Approvals", pri: "P1", built: true, perm: "exec.approve" },
    { id: "flaky", name: "Flakiness & quarantine", pri: "P2", built: true, hidden: true },
    { id: "select", name: "Change-based selection", pri: "Later",
      about: "Run only the tests affected by a change.", will: ["Uses the crawl diff and the coverage mapping"] },
  ] },
  { id: "asb", name: "Automation Scenario Builder", items: [     // owner 9 Dec: the dashboard first, then this order
    { id: "dash", name: "Scenario dashboard", pri: "P1", built: true },
    { id: "scenario", name: "Scenarios", pri: "P1", built: true },
    { id: "runs", name: "Scenario runs", pri: "P1", built: true },
    { id: "dupscen", name: "Duplicate scenario checker", pri: "P1", built: true, perm: "asb.scenario", noPersona: true },   // those who keep scenarios: not Executor, not a persona (owner 9 Dec)
    { id: "fields", name: "Same fields", pri: "P1", built: true, perm: "asb.fields", noPersona: true },   // those who keep them: not Executor, not a persona (owner 9 Dec)
    { id: "keywords", name: "Keywords", pri: "P1", built: true, hidden: true },   // owner 27 Nov (KWC-A): not in the sidebar
    { id: "usage", name: "Keyword usage", pri: "P1", built: true, inside: "keywords" },
  ] },
  { id: "bpi", name: "Business Process Intelligence", items: [
    { id: "intake", name: "Requirements intake", pri: "Later",
      about: "Bring requirements in: user stories, Excel workbooks, documents.", will: ["Upload or paste; Jira later", "Dedup and versioning"] },
    { id: "req", name: "Requirements analysis", pri: "Later",
      about: "From requirements to testable conditions, linked to the application's flows.",
      will: ["Testable conditions, with unclear wording flagged", "A checker rejects conditions that name nothing the crawl found"] },
    { id: "mining", name: "Process mining", pri: "Later",
      about: "Application-agnostic process mining from crawler journeys and test runs.", will: ["Flows, variants, frequencies", "Deviations: runs that left their expected route"] },
    { id: "scen", name: "Scenarios & coverage", pri: "Later",
      about: "Traceability between requirements, flows and tests.", will: ["Requirement ↔ flow ↔ test matrix", "Uncovered requirements and flows"] },
    { id: "gen", name: "Test generation inbox", pri: "Later",
      about: "Draft tests for gaps, waiting for human approval.", will: ["Approve, edit or reject", "Each step names its evidence: observed, reference or story"] },
  ] },
  { id: "ins", name: "Insights", hidden: true, items: [
    { id: "appkpi", name: "Application KPIs", pri: "P1", built: true },
    { id: "feed", name: "Intelligence feed", pri: "P1", built: true },
    { id: "change", name: "Change & impact analysis", pri: "P1",
      about: "What changed between two crawls and which tests it affects.", will: ["New / removed / changed states", "Impacted tests, suggested run set"] },
    { id: "telemetry", name: "Execution telemetry", pri: "NS", built: true },
    { id: "reports", name: "Reports", pri: "NS", built: true },
  ] },
  { id: "admin", name: "Administration", items: [
    { id: "apps", name: "Applications & environments", pri: "P1", built: true },
    { id: "frameworks", name: "Frameworks", pri: "P1", built: true },
    { id: "users", name: "Users", pri: "P1", built: true },
    { id: "projects", name: "Projects", pri: "P1", built: true },
    { id: "roles", name: "Roles", pri: "P1", built: true },
    { id: "project", name: "Project settings", pri: "P1", built: true, perm: "project.manage" },
    { id: "notifications", name: "Notifications", pri: "P1", built: true },
    { id: "costs", name: "Model use", pri: "P1", built: true, perm: "project.manage" },
    { id: "agents", name: "Agent configuration", pri: "P1", built: true },
    { id: "models", name: "Models", pri: "P1", built: true },
    { id: "audit", name: "Audit log", pri: "P1", built: true },
    { id: "settings", name: "Platform settings", pri: "P1", built: true },
    { id: "connectors", name: "Connectors", pri: "P2",
      about: "External systems.", will: ["Jira, Zephyr Scale", "Connector SDK: credentials by reference, sync, health"] },
  ] },
  // owner 9 Dec: the person's own set-up, at the bottom; for everyone who uses the Scenario Builder (SECTION_PERM)
  { id: "config", name: "Configuration", items: [
    { id: "myfw", name: "My frameworks", pri: "P1", built: true },
  ] },
];

// Priorities left out of the sidebar (a section with none left is left out too); their screens still open by link.
// An item with inside (another item's id) opens from that screen, not the sidebar.
// hidden (on an item or a section): left out of the sidebar; its screens still open by link.
// What this host can do (/api/session "host"): a windowsOnly item is left out of the menu when it is not Windows.
export const host = { windows: true };
export const HIDDEN_PRI = ["Later"];

// What a person needs to see a menu (ui.js can): the section's view permission, else the item's own perm.
// Administration is the platform administrators', except Project settings (a project's administrators).
export const SECTION_PERM = { cc: "cc.view", bpi: "cc.view", disc: "disc.view", build: "build.view", asb: "asb.view",
  exec: "exec.view", ins: "ins.view", admin: "platform", config: "asb.view" };

export function permOf(sec, item) {
  return (item && item.perm) || SECTION_PERM[sec.id] || null;
}

// an item marked noPersona is left out for a person who holds a persona in the project: in the side bar, in search,
// and refused when opened by its address
export const personaHides = (item, persona) => !!(persona && item.noPersona);

// allowed(perm): the signed-in person may (sign-in off: everything).
// persona: the person holds a persona in this project (personaHides).
export function sidebarNav(allowed = () => true, persona = false) {
  return NAV.filter((s) => !s.hidden)
    .map((s) => ({ ...s, items: s.items.filter((i) => !HIDDEN_PRI.includes(i.pri) && !i.inside && !i.hidden && (host.windows || !i.windowsOnly) && !personaHides(i, persona) && allowed(permOf(s, i))) }))
    .filter((s) => s.items.length);
}

export function findItem(secId, itemId) {
  const sec = NAV.find((s) => s.id === secId);
  if (!sec) return null;
  const item = itemId ? sec.items.find((i) => i.id === itemId) : sec.items[0];
  return item ? { sec, item } : null;
}

// Where a person lands: the first entry whose permission their role holds (most capable first), so a role is
// read by what it may do, never by its name. route null: the usual start (the getting-started guide, else the
// first screen of the menu).
export const LANDING = [
  { perm: "build.cases", route: null },
  { perm: ["exec.run", "exec.view"], route: "#/exec/runs" },   // a tester: the runs
  { perm: "ins.view", route: "#/ins/reports" },
  { perm: "exec.view", route: "#/exec/results" },
  { perm: "asb.view", route: "#/asb/scenario" },               // a role of the Scenario Builder only: its scenarios
];

export function landingRoute(allowed = () => true) {
  // perm: one permission, or a list the role must hold all of (the runs screen: to start runs and to see them)
  const hit = LANDING.find((l) => [].concat(l.perm).every((p) => allowed(p)));
  return hit ? hit.route : null;
}
