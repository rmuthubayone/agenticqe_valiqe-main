// Live updates (ARC-25): one server-sent-events stream (GET /api/live, qeip/live.py) tells this tab when the
// project's jobs, the person's background tasks or the project's feed change, so screens no longer ask every few
// seconds. Screens listen for "qeip:live-jobs" / "qeip:live-tasks" / "qeip:live-notice" (detail: the event's data).
// live.on is false while the stream is not connected (refused, too many tabs, a proxy that holds it back, the
// server restarting): screens then keep polling as before, the automatic fallback.
//
// One stream per person and project in a browser, whatever the number of tabs: a browser keeps at most six
// connections to one server, and a stream holds one for good. The tab holding the lock "qeip-live:<project>"
// (Web Locks) opens the stream and passes each event to the others (BroadcastChannel); when it closes, another
// tab takes the lock and opens it. A browser without either: each tab opens its own.
import { api, access } from "./ui.js";

export const live = { on: false, jobs: null, tasks: [] };
let source = null;
let again = null;
let channel = null;
let leading = false;
let started = false;
const RETRY_MS = 30000;          // after the stream was refused: polling meanwhile, then try the stream again
const SAFETY_MS = 60000;         // a followed job is looked at this often even when the stream says nothing
const EVENTS = ["jobs", "tasks", "notice"];
const BEAT_MS = 5000;            // the leading tab says it is there this often
// a tab that heard nothing this long from the leading one polls (a frozen tab); long enough for a hidden
// leading tab, whose timers a browser may run only once a minute
const SILENT_MS = 150000;
let heardAt = 0;

function turn(on) {
  if (leading && channel) channel.postMessage({ kind: "on", on });
  if (live.on === on) return;
  live.on = on;
  document.dispatchEvent(new CustomEvent("qeip:live", { detail: { on } }));
}

function told(name, data) {
  if (name === "jobs") live.jobs = data;
  if (name === "tasks") live.tasks = data.tasks || [];
  document.dispatchEvent(new CustomEvent(`qeip:live-${name}`, { detail: data }));
}

function later() {
  if (source) { source.close(); source = null; }
  turn(false);
  clearTimeout(again);
  again = setTimeout(open, RETRY_MS);
}

function open() {
  if (source || typeof EventSource === "undefined") return;
  const q = access.project ? `?project=${encodeURIComponent(access.project)}` : "";
  source = new EventSource(`/api/live${q}`);
  source.addEventListener("open", () => turn(true));
  // the browser connects again by itself after a dropped stream; refused (401 / 403 / 429): it gives up - so do we
  source.addEventListener("error", () => { if (!source || source.readyState === EventSource.CLOSED) later(); else turn(false); });
  for (const name of EVENTS) {
    source.addEventListener(name, (e) => {
      let data = null;
      try { data = JSON.parse(e.data); } catch (err) { return; }
      told(name, data);
      if (channel) channel.postMessage({ kind: "event", name, data });
    });
  }
  source.addEventListener("end", (e) => {
    let reason = "";
    try { reason = JSON.parse(e.data).reason; } catch (err) { /* a bare end */ }
    if (reason !== "renew") later();        // renew: the browser connects again by itself
  });
}

// The other tabs' messages: the leading tab's events and state; a tab that starts asks the leader for its state.
function heard(msg) {
  if (!msg || typeof msg !== "object") return;
  if (msg.kind === "hello" && leading) {
    channel.postMessage({ kind: "on", on: live.on });
    if (live.jobs) channel.postMessage({ kind: "event", name: "jobs", data: live.jobs });
    return;
  }
  if (leading) return;                      // the leading tab hears its own stream only
  heardAt = Date.now();
  if (msg.kind === "on") {
    if (live.on !== !!msg.on) { live.on = !!msg.on; document.dispatchEvent(new CustomEvent("qeip:live", { detail: { on: live.on } })); }
  } else if (msg.kind === "event" && EVENTS.includes(msg.name)) told(msg.name, msg.data);
}

export function startLive() {
  if (started || typeof EventSource === "undefined") return;
  started = true;
  const name = `qeip-live:${access.project || ""}`;
  if (!(navigator.locks && typeof BroadcastChannel !== "undefined")) { open(); return; }
  channel = new BroadcastChannel(name);
  channel.addEventListener("message", (e) => heard(e.data));
  channel.postMessage({ kind: "hello" });
  // held while this tab is open: the lock goes to the next tab when it closes (or reloads)
  navigator.locks.request(name, () => new Promise(() => { leading = true; open(); }));
  setInterval(() => {
    if (leading) channel.postMessage({ kind: "on", on: live.on });
    else if (live.on && Date.now() - heardAt > SILENT_MS) {         // the leading tab went quiet: poll meanwhile
      live.on = false;
      document.dispatchEvent(new CustomEvent("qeip:live", { detail: { on: false } }));
    }
  }, BEAT_MS);
}

// Call fn when one of the jobs ids moves (its status, or its log grew) - told by the stream while it is on, else
// after ms (polling). Returns a function that cancels the wait.
export function whenJobsMove(ids, fn, ms) {
  let timer = null;
  let done = false;
  const fire = () => { if (done) return; done = true; stop(); fn(); };
  const seen = new Map(((live.jobs && live.jobs.active) || []).map((j) => [j.id, `${j.status}:${j.log_size}`]));
  const onJobs = (e) => {
    const d = e.detail || {};
    if ((d.ended || []).some((j) => ids.includes(j.id))) return fire();
    const mine = (d.active || []).filter((j) => ids.includes(j.id));
    if (mine.some((j) => seen.get(j.id) !== `${j.status}:${j.log_size}`)) return fire();
    if (!mine.length && ids.some((id) => seen.has(id))) fire();        // left the list: it ended
  };
  const onLive = () => { if (!live.on) fire(); };
  function stop() {
    clearTimeout(timer);
    document.removeEventListener("qeip:live-jobs", onJobs);
    document.removeEventListener("qeip:live", onLive);
  }
  if (live.on) {
    document.addEventListener("qeip:live-jobs", onJobs);
    document.addEventListener("qeip:live", onLive);       // the stream lost: back to polling at once
    timer = setTimeout(fire, SAFETY_MS);                  // a job that came and went between two events
  } else timer = setTimeout(fire, ms);
  return () => { done = true; stop(); };
}

// Call fn whenever the project's jobs move (a job started, ended or changed status; logs: a log grew too) or, with
// notices, the project's feed has new events (FEA-14) - told by the stream while it is on, so nothing is asked
// meanwhile; while it is off, every ms (polling, the fallback). A hidden tab, or when() false (the person is reading
// further down), waits and refreshes once it can. Returns a function that stops it.
export function refreshLive(fn, ms, { jobs = true, logs = false, notices = false, when = () => true } = {}) {
  let missed = false;
  const run = () => { missed = false; fn(); };
  const timer = setInterval(() => { if (!document.hidden && when() && (!live.on || missed)) run(); }, ms);
  const told = () => { if (document.hidden || !when()) missed = true; else run(); };
  const onJobs = (e) => { const d = e.detail || {}; if (d.moved || (logs && (d.active || []).length)) told(); };
  if (jobs) document.addEventListener("qeip:live-jobs", onJobs);
  if (notices) document.addEventListener("qeip:live-notice", told);
  return () => {
    clearInterval(timer);
    document.removeEventListener("qeip:live-jobs", onJobs);
    document.removeEventListener("qeip:live-notice", told);
  };
}

// Call fn once, when the project's jobs next move (logs: or a log grows) - told by the stream while it is on (with a
// slow look after SAFETY_MS in case), else after ms (polling, the fallback). For a screen that asks again only
// while something runs. Returns a function that cancels the wait.
export function whenAnyJobMoves(fn, ms, { logs = false } = {}) {
  let timer = null;
  let done = false;
  const fire = () => { if (done) return; done = true; stop(); fn(); };
  const onJobs = (e) => { const d = e.detail || {}; if (d.moved || logs) fire(); };
  const onLive = () => { if (!live.on) fire(); };
  function stop() {
    clearTimeout(timer);
    document.removeEventListener("qeip:live-jobs", onJobs);
    document.removeEventListener("qeip:live", onLive);
  }
  if (live.on) {
    document.addEventListener("qeip:live-jobs", onJobs);
    document.addEventListener("qeip:live", onLive);       // the stream lost: back to polling at once
    timer = setTimeout(fire, Math.max(ms, SAFETY_MS));
  } else timer = setTimeout(fire, ms);
  return () => { done = true; stop(); };
}

// A background task (a PDF being printed, qeip/tasks.py) until it ends: told by the stream while it is on, else
// asked each second. Resolves with the task ({state: "DONE" | "FAILED", message, download}).
export function taskDone(task, { timeoutMs = 180000 } = {}) {
  const ended = (t) => t && (t.state === "DONE" || t.state === "FAILED");
  if (ended(task)) return Promise.resolve(task);
  return new Promise((resolve, reject) => {
    let timer = null;
    const until = Date.now() + timeoutMs;
    const finish = (t) => { clearTimeout(timer); document.removeEventListener("qeip:live-tasks", onTasks); resolve(t); };
    const onTasks = (e) => { const t = (e.detail.tasks || []).find((x) => x.id === task.id); if (ended(t)) finish(t); };
    async function ask() {
      if (Date.now() > until) { document.removeEventListener("qeip:live-tasks", onTasks); reject(new Error("the task did not end in time")); return; }
      try {
        const t = await api(`/api/tasks/${encodeURIComponent(task.id)}`, { background: true });
        if (ended(t)) return finish(t);
      } catch (err) { document.removeEventListener("qeip:live-tasks", onTasks); reject(err); return; }
      timer = setTimeout(ask, live.on ? 15000 : 1000);       // the stream tells the end; a slow look in case
    }
    document.addEventListener("qeip:live-tasks", onTasks);
    timer = setTimeout(ask, live.on ? 15000 : 1000);
  });
}
