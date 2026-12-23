// Tell me when a long job ends (FEA-11): when a job the person started, or watches (they opened it while it ran),
// ends while they are on another screen, a notice shows in the page with a link to the job, and the browser's own
// notification too when the person allowed it and the tab is not in front. Told by the live stream (live.js): its
// jobs event says which ended jobs are the person's own ("mine", qeip/live.py). While the stream is off (ARC-47) the
// jobs this browser started or watches are asked for one by one, now and then, and told the same way.
//
// The person turns it off (and on) from their menu or from a notice itself: kept with their account when signed in
// (PUT /api/account/preferences), else in this browser.
import { api, access, storage, errorText, toast, goesByItself, TOAST_MS } from "./ui.js";
import { live } from "./live.js";

const WATCHED = "qeip.watched";          // ids of the jobs this browser watches, newest last
const WATCH_KEEP = 50;
const OFF = "qeip.jobnotice.off";        // sign-in off: this browser's choice
const POLL_MS = 5000;                    // without the stream: how often the watched jobs are asked for
const SHOWN_MAX = 4;                     // notices in the page at once (the oldest goes)
const ENDED = { DONE: "finished", FAILED: "failed", CANCELLED: "was cancelled", GONE: "ended" };
// NEW-156: a run of tests says what it came to ("Pass", "Fail: 2 of 5 failed"); a notice is good only when it passed
const RESULT_ENDED = { Pass: "passed", Fail: "failed", Error: "could not run", Stopped: "was stopped" };
const endedWords = (j) => (j.result && RESULT_ENDED[j.result.word]) || ENDED[j.status] || `ended: ${j.status}`;
const good = (j) => (j.result ? j.result.word === "Pass" : j.status === "DONE");

const showing = new Map();               // job id -> how many screens show it now
const told = new Set();
let linkOf = () => "";
let started = false;

function watched() {
  try { return JSON.parse(storage(WATCHED) || "[]"); } catch (e) { return []; }
}

// The person opened this job while it ran: they hear of its end. Returns a function to call when the screen that
// shows the job closes (while it is open, its end is not told: the person sees it there).
export function watchJob(id) {
  if (!id) return () => {};
  storage(WATCHED, JSON.stringify([...watched().filter((x) => x !== id), id].slice(-WATCH_KEEP)));
  showing.set(id, (showing.get(id) || 0) + 1);
  let open = true;
  return () => {
    if (!open) return;
    open = false;
    const n = (showing.get(id) || 1) - 1;
    if (n > 0) showing.set(id, n); else showing.delete(id);
  };
}

export function noticesOn() {
  if (access.user) return !(access.user.preferences && access.user.preferences.job_end_notice === false);
  return storage(OFF) !== "1";
}

// Turn the notices on or off for this person; turning them on asks the browser may it notify (once).
export async function setNotices(on) {
  if (access.user) {
    const r = await api("/api/account/preferences", { method: "PUT", body: { preferences: { job_end_notice: !!on } } });
    access.user.preferences = r.preferences;
  } else storage(OFF, on ? "0" : "1");
  if (on && typeof Notification !== "undefined" && Notification.permission === "default") {
    try { await Notification.requestPermission(); } catch (e) { /* the browser says no */ }
  }
  document.dispatchEvent(new CustomEvent("qeip:jobnotice", { detail: { on: !!on } }));
}

function box() {
  let el = document.getElementById("jobNotices");
  if (!el) {
    el = document.createElement("div");
    el.id = "jobNotices";
    el.className = "jobnotices";
    el.setAttribute("role", "status");
    el.setAttribute("aria-live", "polite");
    document.body.appendChild(el);
  }
  return el;
}

function sentence(j) {
  const what = j.title || j.kind || "A job";
  // NEW-124: a failed run says what to do next ("Next: Rebuild"), its reason is on the job's page
  return `${what}${j.app && !(j.title || "").includes(j.app) ? ` (${j.app})` : ""} ${endedWords(j)}${j.result && j.result.detail ? ` (${j.result.detail})` : ""}${j.next ? `. ${j.next}` : ""}`;
}

function show(j) {
  const link = linkOf(j) || "";
  const el = document.createElement("div");
  el.className = `toast jobnotice ${good(j) ? "ok" : "bad"}`;
  el.dataset.job = j.id;
  const text = document.createElement("span");
  text.textContent = sentence(j);
  el.appendChild(text);
  if (link) {
    const a = document.createElement("a");
    a.href = link;
    a.textContent = "Open the job";
    a.addEventListener("click", () => el.remove());
    el.appendChild(a);
  }
  const off = document.createElement("button");
  off.type = "button";
  off.className = "btn sm ghost";
  off.textContent = "Stop these notices";
  off.addEventListener("click", async () => {
    try { await setNotices(false); el.remove(); toast("Job end notices are off: turn them on again from your menu", "ok"); }
    catch (e) { toast(errorText(e), "bad"); }
  });
  el.appendChild(off);
  const x = document.createElement("button");
  x.type = "button";
  x.className = "toast-x";
  x.setAttribute("aria-label", "Close");
  x.textContent = "×";
  x.addEventListener("click", () => el.remove());
  el.appendChild(x);
  const list = box();
  list.appendChild(el);
  goesByItself(el, good(j) ? TOAST_MS.good : TOAST_MS.trouble);       // NEW-116: after 5 s, 7 s when it failed
  while (list.children.length > SHOWN_MAX) list.firstElementChild.remove();
  // the browser's own notification: allowed by the person, and the tab is not in front
  if (typeof Notification !== "undefined" && Notification.permission === "granted" && (document.hidden || !document.hasFocus())) {
    try {
      const n = new Notification("VALIQE", { body: sentence(j), tag: `qeip-job-${j.id}` });
      n.onclick = () => { window.focus(); if (link) location.hash = link; n.close(); };
    } catch (e) { /* a browser that notifies only from a service worker */ }
  }
}

// Ended jobs the person started or watches, not shown on the screen they are on: told once each.
export function tell(ended) {
  if (!noticesOn()) return;
  const mine = new Set(watched());
  for (const j of ended || []) {
    if (!j || !j.id || told.has(j.id) || !(j.mine || mine.has(j.id))) continue;
    told.add(j.id);
    if (mine.has(j.id)) storage(WATCHED, JSON.stringify(watched().filter((x) => x !== j.id)));
    if (showing.has(j.id)) continue;               // the person is looking at it
    show(j);
  }
}

// Without the live stream: ask for each job this browser watches that no screen shows; one that has ended is told.
async function pollWatched() {
  if (live.on || document.hidden || !noticesOn()) return;
  for (const id of watched().filter((x) => !showing.has(x) && !told.has(x))) {
    try {
      const j = await api(`/api/jobs/${encodeURIComponent(id)}`, { background: true });
      if (j && j.status && !["QUEUED", "RUNNING"].includes(j.status)) {
        tell([{ id, status: j.status, kind: j.kind, app: j.app, title: j.title, result: j.result, mine: true, next: j.next_words || "" }]);
      }
    } catch (e) {
      if (e && e.status === 404) tell([{ id, status: "GONE", mine: true }]);
    }
  }
}

// Start telling: link(job) is the address of a job's screen in this page ("" for none).
export function startJobNotices({ link } = {}) {
  if (typeof link === "function") linkOf = link;
  if (started) return;
  started = true;
  document.addEventListener("qeip:live-jobs", (e) => tell((e.detail || {}).ended));
  setInterval(pollWatched, POLL_MS);
  // without sign-in the server cannot tell whose job it is: this browser keeps the jobs it started
  document.addEventListener("qeip:job-started", (e) => {
    const ids = ((e.detail || {}).ids || []).filter(Boolean);
    if (ids.length) storage(WATCHED, JSON.stringify([...watched().filter((x) => !ids.includes(x)), ...ids].slice(-WATCH_KEEP)));
  });
}

// The person's switch, for a menu: a button that says the state and turns it over.
export function noticeSwitch(button) {
  if (!button) return;
  const say = () => {
    const on = noticesOn();
    button.textContent = on ? "Job end notices: on" : "Job end notices: off";
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.title = on ? "You are told when a job you started or opened ends while you are on another screen" : "Turn on to be told when your jobs end";
  };
  say();
  button.addEventListener("click", async (e) => {
    e.stopPropagation();
    try { await setNotices(!noticesOn()); } catch (err) { toast(errorText(err), "bad"); }
    say();
  });
  document.addEventListener("qeip:jobnotice", say);
}
