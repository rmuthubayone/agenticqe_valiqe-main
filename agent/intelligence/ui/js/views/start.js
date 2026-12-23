// Getting started: the path from an empty portal to a first result - project, application, crawl, test cases,
// build, run, results - each step done or not (from what the portal holds), with the next one to take.
// The first screen while the path is not finished (app.js firstScreen); always open from Help and the search.

import { api, esc, ago, can, access, forApp, storage, $, $$ } from "../ui.js";

export const HIDE_KEY = "qeip.guide.hidden";
const ACTIVE = ["QUEUED", "RUNNING"];
const ENDED_WELL = ["DONE", "on disk"];

// Has the portal everything a first result needs? (Without asking the server: the context the shell holds.)
export function pathFinished(ctx) {
  const card = ctx.card || {};
  return !!(ctx.apps && ctx.apps.length && card.run && !ACTIVE.includes(card.run.status));
}

export const guideHidden = () => storage(HIDE_KEY) === "1";

// The steps, each { id, title, why, state: done | now | running | todo | optional, said, actions }.
// tests: the number of test cases of the active application (null: not known).
export function setupSteps(ctx, tests) {
  const card = ctx.card || {};
  const projects = ctx.projects || [];
  const hasApp = !!(ctx.apps && ctx.apps.length);
  const job = (j, noun) => (!j ? null : ACTIVE.includes(j.status) ? `${noun} is under way`
    : `last ${noun}: ${String(j.status).toLowerCase()}, ${ago(j.at)}`);
  const steps = [
    { id: "project", title: "Choose or create a project", perm: "platform",
      why: "A project holds the applications, test cases and people of one team.",
      done: !!access.project || projects.length > 0,
      optional: !access.user && !projects.length,
      said: access.user ? (access.user.project_name ? `You work in ${access.user.project_name}.` : "") : projects.length ? `${projects.length} project${projects.length === 1 ? "" : "s"}.` : "Not needed while one team uses VALIQE.",
      actions: [["#/admin/projects", "Projects"]] },
    { id: "app", title: "Add the application to test", perm: "platform",
      why: "Its address, its environments and how to sign in to it.",
      done: hasApp, said: hasApp ? `${ctx.apps.length} application${ctx.apps.length === 1 ? "" : "s"}; this one: ${(ctx.apps.find((a) => a.app === ctx.app) || {}).title || ctx.app}.` : "",
      actions: [["#/admin/apps", "Applications & environments"]] },
    { id: "crawl", title: "Crawl the application", perm: "disc.crawl",
      why: "A crawl explores it as a tester would and records its pages, what they show and how they lead to each other.",
      done: !!card.crawl && ENDED_WELL.includes(card.crawl.status), running: !!card.crawl && ACTIVE.includes(card.crawl.status),
      said: job(card.crawl, "crawl"), quick: "crawl", actions: [["#/disc/crawl", "Crawl jobs"]] },
    { id: "cases", title: "Write or upload test cases", perm: "build.cases",
      why: "Plain sentences, one action word a step: Open, Click, Enter, Verify…",
      done: tests > 0, said: tests > 0 ? `${tests} test case${tests === 1 ? "" : "s"}.` : "",
      actions: [["#/build/cases/new", "New test case"], ["#/build/cases/upload", "Upload a file"]] },
    { id: "build", title: "Build the automated tests", perm: "build.run",
      why: "A build turns the test cases into tests in your project's framework, using what the crawl found.",
      done: !!card.build && card.build.status === "DONE", running: !!card.build && ACTIVE.includes(card.build.status),
      said: job(card.build, "build"), quick: "build", actions: [["#/build/builds", "Builds"]] },
    { id: "run", title: "Run them", perm: "exec.run",
      why: "A run records each step's result, with a screenshot where a step failed. A build starts one by itself when it succeeds.",
      done: !!card.run && !ACTIVE.includes(card.run.status), running: !!card.run && ACTIVE.includes(card.run.status),
      said: job(card.run, "run"), quick: "run", actions: [["#/exec/runs", "Runs"]] },
    { id: "results", title: "Read the results", perm: "exec.view",
      why: "What passed, what failed and why, test by test.",
      done: false, ready: !!card.run && !ACTIVE.includes(card.run.status),
      actions: [["#/exec/results", "Results"], ["#/exec/triage", "Failure triage"]] },
  ];
  let next = null;
  steps.forEach((s) => {
    if (s.id === "results") s.state = s.ready && !next ? "now" : "todo";
    else s.state = s.done ? "done" : s.optional ? "optional" : s.running ? "running" : next ? "todo" : "now";
    if (s.state === "now" || s.state === "running") next = next || s;
  });
  return steps;
}

const STATE_WORD = { done: "Done", now: "Next step", running: "Under way", todo: "To do", optional: "Optional" };

export async function gettingStarted(page, ctx) {
  page.innerHTML = `<h1>Getting started</h1><p class="sub">From an application to its first test results, step by step</p><span class="spin"></span>`;
  let tests = null;
  if (ctx.app && can("build.view")) {
    try { tests = (await api(forApp("/api/testcases"))).tests.length; } catch (e) { tests = null; }
  }
  // the next step of the active application, as the home screen shows it (ARC-47): from the portfolio's figures
  let figures = null;
  if (ctx.app && can("cc.view")) {
    try { figures = ((await api("/api/portfolio")).apps || []).find((a) => a.app === ctx.app) || null; } catch (e) { figures = null; }
  }
  if (!page.isConnected) return;
  const steps = setupSteps(ctx, tests);
  const next = steps.find((s) => s.state === "now" || s.state === "running");
  const finished = steps.filter((s) => s.state === "done" || s.state === "optional").length;
  page.innerHTML = `<h1>Getting started</h1><p class="sub">From an application to its first test results, step by step</p>
    ${nextStepCard(figures, { here: true })}
    <div class="card"><div class="toolbar"><b>${finished} of ${steps.length} steps done</b>
      <span class="gs-meter" role="img" aria-label="${finished} of ${steps.length} steps done"><span style="width:${Math.round((finished / steps.length) * 100)}%"></span></span>
      <button class="btn sm right" data-hide>${guideHidden() ? "Open this guide first again" : "Don't open this guide first"}</button></div>
      <ol class="setup">${steps.map((s, i) => {
        const allowed = can(s.perm);
        const acts = !allowed && s.state !== "done"
          ? `<span class="small muted">Someone whose role allows it takes this step (it needs “${esc(access.labels[s.perm] || (s.perm === "platform" ? "platform administrator" : s.perm))}”).</span>`
          : `${s.quick && s.state !== "done" ? `<button class="btn ${s === next ? "primary" : ""}" data-quick-step="${s.quick}">${esc({ crawl: "Start a crawl", build: "Start a build", run: "Start a run" }[s.quick])}</button>` : ""}
            ${s.actions.map(([href, label], k) => `<a class="btn ${s === next && !s.quick && k === 0 ? "primary" : ""}${s.state === "done" ? " sm" : ""}" href="${href}">${esc(label)}</a>`).join("")}`;
        return `<li class="setup-step ${s.state}"${s === next ? ' aria-current="step"' : ""}>
          <span class="setup-no" aria-hidden="true">${s.state === "done" ? "✓" : i + 1}</span>
          <div class="setup-body"><div class="toolbar" style="gap:8px"><h2>${esc(s.title)}</h2><span class="setup-state">${STATE_WORD[s.state]}</span></div>
            <p class="small muted">${esc(s.why)}${s.said ? ` <span class="setup-said">${esc(s.said)}</span>` : ""}</p>
            ${s.state === "done" && s.id !== "project" && s.id !== "app" ? "" : `<div class="toolbar">${acts}</div>`}</div></li>`;
      }).join("")}</ol></div>
    <p class="small muted">${next ? `Next: <b>${esc(next.title)}</b>.` : "Every step is done."} Find any screen, application, test case or job with the search in the top bar (press / to go there).</p>`;
  $("[data-hide]", page).addEventListener("click", (e) => {
    const hide = !guideHidden();
    storage(HIDE_KEY, hide ? "1" : "0");
    e.target.textContent = hide ? "Open this guide first again" : "Don't open this guide first";
  });
  // Start a crawl / build / run: the top bar's own start dialog
  $$("[data-quick-step]", page).forEach((b) => b.addEventListener("click", () => {
    const q = document.querySelector(`header [data-quick="${b.dataset.quickStep}"]`);
    if (q) q.click();
  }));
}

// The next step for one application, from the portfolio's figures for it (crawl, test cases, built tests,
// runs): { title, why, href, label, perm } or null when the path to a first result is done.
export function nextStepFor(a) {
  const t = a.tests || {};
  if (!a.crawl) return { title: "Crawl the application", why: "A crawl records its pages and how they lead to each other.",
    href: "#/disc/crawl", label: "Crawl jobs", perm: "disc.crawl" };
  if (!t.total) return { title: "Add or record test cases", why: "Plain sentences, one action word a step; or record them in the browser.",
    href: "#/build/cases", label: "Test cases", perm: "build.cases" };
  if (!t.built) return { title: "Build the automated tests", why: "A build turns the test cases into tests in the project's framework.",
    href: "#/build/builds", label: "Builds", perm: "build.run" };
  if (!t.run) return { title: "Run the tests", why: "A run records each step's result.",
    href: "#/exec/runs", label: "Runs", perm: "exec.run" };
  return null;
}

// The card on the home screen: the active application's next step (nothing once it has results).
export function nextStepCard(a, { here = false } = {}) {
  const n = a && nextStepFor(a);
  if (!n) return "";
  const body = can(n.perm) ? `<a class="btn primary" href="${n.href}">${esc(n.label)}</a>`
    : `<span class="small muted">Someone whose role allows it takes this step.</span>`;
  return `<div class="card" data-next-step><div class="toolbar"><h2 style="margin:0">Next step for ${esc(a.app)}: ${esc(n.title)}</h2><span class="right">${body}</span></div>
    <p class="small muted" style="margin:6px 0 0">${esc(n.why)}${here ? "" : ' <a href="#/start">All the steps</a>'}</p></div>`;
}
