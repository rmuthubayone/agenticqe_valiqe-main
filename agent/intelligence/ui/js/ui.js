// UI helpers: escaping, API calls, toasts, dialogs, tables, status pills, time formats.

import { icon } from "./icons.js";

export const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// ---------------- API ----------------

export class ApiError extends Error {
  constructor(status, message, detail) { super(message); this.status = status; this.detail = detail; }
}

// The signed-in person and the project they work in (app.js sets both from /api/session).
// Every call names the project (X-QEIP-Project); can(perm) says what the person may do in it.
export const access = { user: null, project: null, labels: {}, zone: null };
// The server's time zone, sent once in /api/session (server_zone.py): "IST (UTC+05:30)". Every screen that shows a
// time of day the server keeps (a schedule, the backup time) says it with this; "" until the session is read.
export const zoneLabel = () => (access.zone && access.zone.label) || "";
export const zoneNote = () => (zoneLabel() ? `server time, ${zoneLabel()}` : "server time");

// A role of the Automation Scenario Builder alone (Executor, a custom role like it): no permission outside it (the
// logs of its own runs aside). The header and side bar leave out what serves the other modules (owner, 9 Dec).
export function scenarioOnly() {
  const u = access.user;
  return !!u && !u.platform_admin && (u.perms || []).every((p) => p.startsWith("asb.") || p === "exec.logs");
}

export function can(perm) {
  const u = access.user;
  if (!u) return true;                 // sign-in is off: everything, as before
  if (perm === "platform") return !!u.platform_admin;
  return (u.perms || []).includes(perm);
}

// Where a person goes after their run was kept waiting for an approval (NEW-167): the approvals screen for someone who
// may decide them (administrators), the runs for everyone else (the screen is not in their menu).
export const approvalsHome = () => (can("exec.approve") ? "#/exec/approvals" : "#/exec/runs");

// A control marked data-perm="<permission>" is disabled when the person's role does not allow it, with a
// tooltip naming the permission; it stays disabled when a screen enables it again (watchPermissions).
function gateOne(el) {
  const perm = el.dataset.perm;
  if (!perm || can(perm)) return;
  if (!el.classList.contains("no-perm")) {
    el.classList.add("no-perm");
    el.setAttribute("aria-disabled", "true");
    el.title = `Your role does not allow this (needs “${access.labels[perm] || perm}”)`;
    el.querySelectorAll("input, select, button").forEach((c) => { c.disabled = true; });
    // a link cannot be disabled: it leaves the Tab order, and a click or Enter on it does nothing (blockedClicks)
    if (el.tagName === "A") el.tabIndex = -1;
  }
  if ("disabled" in el && !el.disabled) el.disabled = true;
}

export function gate(root = document) {
  if (!access.user || !root.querySelectorAll) return;
  if (root.dataset && root.dataset.perm) gateOne(root);
  root.querySelectorAll("[data-perm]").forEach(gateOne);
}

export function watchPermissions(root) {
  if (!access.user) return;
  gate(root);
  new MutationObserver((changes) => {
    for (const m of changes) {
      if (m.type === "attributes") gateOne(m.target);
      else m.addedNodes.forEach((n) => { if (n.nodeType === 1) gate(n); });
    }
  }).observe(root, { subtree: true, childList: true, attributes: true, attributeFilter: ["disabled"] });
}

// background: a poll the person did not ask for (it does not keep an idle session alive).
export async function api(path, { method = "GET", body, background = false } = {}) {
  const asked = screenOf();           // the screen the call started on (BUG-87): a late error is labelled with it
  try { return await apiCall(path, { method, body, background }); }
  catch (e) { if (e && typeof e === "object" && asked.path !== screenOf().path) e.from = asked.name; throw e; }
}

async function apiCall(path, { method, body, background }) {
  // X-Requested-With: the server refuses a write that is neither JSON nor marked so (a page of another site cannot set it)
  const opts = { method, headers: { "X-Requested-With": "VALIQE" } };
  if (access.project) opts.headers["X-QEIP-Project"] = access.project;
  if (background) opts.headers["X-QEIP-Background"] = "1";
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  const ctype = res.headers.get("Content-Type") || "";
  if (!ctype.includes("application/json")) {
    if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status}`);
    return res;
  }
  const data = await res.json();
  if (res.status === 401 && path !== "/api/login") document.dispatchEvent(new CustomEvent("qeip:signin", { detail: data.error }));
  if (!res.ok) throw new ApiError(res.status, data.error || `HTTP ${res.status}`, data.detail);
  if (method !== "GET" && data) {      // a job this browser started: the notice of its end is its own (FEA-11)
    // the job as its id or as an object {id, status} (a start call may answer either)
    const ids = [].concat(data.job || [], Array.isArray(data.jobs) ? data.jobs : [])
      .map((x) => (x && typeof x === "object" ? x.id : x)).filter((x) => typeof x === "string" && x);
    if (ids.length) document.dispatchEvent(new CustomEvent("qeip:job-started", { detail: { ids } }));
  }
  return data;
}

// The selected application (app.js keeps it): forApp(path) asks for that application's data only.
export const scope = { app: null };

// A screen with unsaved work sets check: async () => true to leave, false to stay (the router asks it first).
export const leaveGuard = { check: null };
export function forApp(path) {
  if (!scope.app) return path;
  return path + (path.includes("?") ? "&" : "?") + "app=" + encodeURIComponent(scope.app);
}

export function errorText(err) {
  const text = errorBody(err);
  return err && err.from ? `${text} (from the “${err.from}” screen)` : text;
}

function errorBody(err) {
  if (err && err.detail && typeof err.detail === "object") {
    return `${err.message}: ` + Object.entries(err.detail).map(([k, v]) => `${k}: ${v}`).join("; ");
  }
  return err && err.message ? err.message : String(err);
}

// ---------------- toasts / dialogs ----------------

// The messages of this visit, newest first (the header's Messages list shows them): an error toast
// stays until it is closed or the next message comes, and every message can be read again here after its toast has gone.
export const messages = [];
const KEPT_MESSAGES = 30;

// The screen shown now: its address path and its name in plain words (its heading), for the error history (FEA-13)
function screenOf() {
  const h1 = document.querySelector("#page h1");
  const path = (location.hash || "").split("?")[0].replace(/^#\/?/, "");
  return { path, name: (h1 && h1.textContent.trim()) || path };
}

// NEW-116: the one timing of every message that goes by itself: one that says something went well after 5 s, one about
// a job that failed or was stopped after 7 s. The time stands still while the pointer is over the message or the
// keyboard focus is inside it (it goes on with what was left), and its own close button still closes it at once.
export const TOAST_MS = { good: 5000, trouble: 7000 };

const HOVER_GRACE_MS = 2000;          // what is left to a notice that was held after its time was up
const HOVER_LOOK_MS = 250;            // how often a notice that is up looks whether the pointer is still over it
const pointer = { x: -1, y: -1 };     // where the pointer last was: a notice that appears under a pointer that does not
document.addEventListener("mousemove", (e) => { pointer.x = e.clientX; pointer.y = e.clientY; }, { capture: true, passive: true });
function overIt(el) {                 // move gets no mouseenter, and :hover is not worked out until the pointer moves
  const r = el.getBoundingClientRect();
  return el.matches(":hover") || (pointer.x >= r.left && pointer.x <= r.right && pointer.y >= r.top && pointer.y <= r.bottom)
    || el.contains(document.activeElement);
}

export function goesByItself(el, ms) {
  let left = ms;
  let since = 0;
  let timer = null;
  let waited = false;
  const hold = () => {
    if (!timer) return;
    clearTimeout(timer);
    timer = null;
    left = Math.max(0, left - (Date.now() - since));
  };
  const expire = () => {
    timer = null;
    // NEW-146: when the time is up and the pointer (or the focus) is over it, whether or not it moved, it stays; a
    // short time is left once it is not
    if (overIt(el)) { waited = true; left = HOVER_GRACE_MS; run(HOVER_LOOK_MS); }
    else if (waited) { waited = false; run(HOVER_GRACE_MS); }
    else el.remove();
  };
  const run = (wait = left) => {
    if (timer) return;
    since = Date.now();
    timer = setTimeout(expire, wait);
  };
  const resume = () => { if (!overIt(el)) run(); };
  el.addEventListener("mouseenter", hold);
  el.addEventListener("mouseleave", (e) => { pointer.x = e.clientX; pointer.y = e.clientY; resume(); });   // before its mousemove
  el.addEventListener("focusin", hold);
  el.addEventListener("focusout", () => setTimeout(resume, 0));
  run();
}

export function toast(message, kind = "") {
  // a late error already says which screen it came from (errorText); else the one shown now
  const late = /\(from the “(.+)” screen\)$/.exec(String(message));
  const screen = late ? late[1] : screenOf().name;
  messages.unshift({ text: String(message), kind, at: Date.now() / 1000, screen });
  messages.length = Math.min(messages.length, KEPT_MESSAGES);
  document.dispatchEvent(new CustomEvent("qeip:message", { detail: { kind } }));
  const box = document.getElementById("toasts");
  if (!box) return;
  box.querySelectorAll(".toast.bad").forEach((old) => old.remove());       // the next message closes an error (still in Messages)
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  const text = document.createElement("span");
  text.textContent = message;
  el.appendChild(text);
  if (kind === "bad") {
    el.setAttribute("role", "alert");
    const x = document.createElement("button");
    x.type = "button";
    x.className = "toast-x";
    x.setAttribute("aria-label", "Close this message");
    x.title = "Close (it stays in Messages)";
    x.innerHTML = icon("close");
    x.addEventListener("click", () => el.remove());
    el.appendChild(x);
  } else {
    goesByItself(el, TOAST_MS.good);
  }
  box.appendChild(el);
}

// ---- modal dialogs: named by their heading, Tab kept inside, the page behind inert, focus given back ----

const openDialogs = [];
let dialogSeq = 0;
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), '
  + 'textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

export function focusables(root) {
  return $$(FOCUSABLE, root).filter((el) => !el.closest("[inert]") && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
}

// While a dialog is open everything else on the page is inert (no click, no Tab, hidden from screen readers);
// the toasts stay usable.
function syncInert() {
  const top = openDialogs[openDialogs.length - 1];
  [...document.body.children].forEach((el) => {
    if (el.tagName === "SCRIPT" || el.id === "toasts") return;
    const inert = !!top && el !== top.back;
    if (el.inert !== inert) el.inert = inert;
  });
}

// The screen's heading takes the focus (after a dialog whose opener is gone, and after navigation).
export function focusHeading(root = document.getElementById("page")) {
  if (!root) return;
  const target = root.querySelector("h1") || root;
  if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
  target.focus();
}

document.addEventListener("keydown", (e) => {
  const top = openDialogs[openDialogs.length - 1];
  if (!top) return;
  if (e.key === "Escape") {
    // a control inside the dialog that uses Escape itself (a list it opened) says so with preventDefault
    if (e.defaultPrevented) return;
    e.preventDefault();
    top.close();
  } else if (e.key === "Tab") {
    const list = focusables(top.box);
    if (!list.length) { e.preventDefault(); top.box.focus(); return; }
    const first = list[0], last = list[list.length - 1];
    const inside = top.box.contains(document.activeElement);
    if (e.shiftKey && (!inside || document.activeElement === first || document.activeElement === top.box)) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && (!inside || document.activeElement === last)) { e.preventDefault(); first.focus(); }
  }
});

// The opener again when a refresh drew it anew while the dialog was open: the same kind of element with the
// same id or data-* values (a list's "Stop" button of the same job).
function openerKey(el) {
  if (!el || el === document.body || !el.tagName) return null;
  if (el.id) return `#${CSS.escape(el.id)}`;
  const data = [...el.attributes].filter((a) => a.name.startsWith("data-") && a.name !== "data-sv");
  return data.length ? el.tagName.toLowerCase() + data.map((a) => `[${a.name}="${CSS.escape(a.value)}"]`).join("") : null;
}

// onClose: called once however the dialog closes (its buttons, Esc, a click beside it).
// label: the dialog's name when it has no heading (else its first heading, or its first paragraph, names it).
export function dialog(html, { wide = false, onClose = null, label = null } = {}) {
  const opener = document.activeElement;
  const openerSel = openerKey(opener);
  const back = document.createElement("div");
  back.className = "backdrop";
  back.innerHTML = `<div class="dialog ${wide ? "wide" : ""}" role="dialog" aria-modal="true" tabindex="-1">${html}</div>`;
  const box = back.firstElementChild;
  const head = label ? null : box.querySelector("h1, h2, h3") || box.querySelector("p");
  if (head) {
    if (!head.id) head.id = `dlg-${++dialogSeq}`;
    box.setAttribute("aria-labelledby", head.id);
  } else box.setAttribute("aria-label", label || "Dialog");
  document.body.appendChild(back);
  let closed = false;
  const entry = { back, box, close: null };
  const close = () => {
    if (closed) return;
    closed = true;
    const at = openDialogs.indexOf(entry);
    if (at >= 0) openDialogs.splice(at, 1);
    back.remove();
    syncInert();
    // the focus goes back to what opened the dialog; when that is gone (the screen was drawn again), to the heading
    const again = opener && opener.isConnected ? opener : openerSel ? document.querySelector(openerSel) : null;
    if (again && again !== document.body && !again.closest("[inert]")) again.focus();
    else if (!openDialogs.length) focusHeading();
    if (onClose) onClose();
  };
  entry.close = close;
  openDialogs.push(entry);
  syncInert();
  back.addEventListener("click", (e) => { if (e.target === back) close(); });
  $$("[data-close]", back).forEach((b) => b.addEventListener("click", close));
  const first = back.querySelector("input:not([type=hidden]),select,textarea,button");
  (first || box).focus();
  return { el: box, close };
}

// danger: the action destroys or stops something (Delete, Stop): its button is the red one.
// cancelLabel: the other answer, in words that cannot be read as the action ("Keep it running", not "Cancel").
export function confirmDialog(message, okLabel = "OK", { danger = false, cancelLabel = "Cancel" } = {}) {
  return new Promise((resolve) => {
    // Esc or a click beside it answers "no" too (BUG-29): a caller never waits for ever
    const d = dialog(`<p>${esc(message)}</p><div class="toolbar"><button class="btn ${danger ? "danger" : "primary"}" data-ok>${esc(okLabel)}</button><button class="btn" data-close>${esc(cancelLabel)}</button></div>`,
      { onClose: () => resolve(false) });
    d.el.querySelector("[data-ok]").addEventListener("click", () => { resolve(true); d.close(); });
  });
}

// ---------------- formatting ----------------

export const pill = (status) => status
  ? `<span class="st ${esc(String(status).replace(/\s+/g, "_").toUpperCase())}">${esc(status)}</span>` : "—";

export const dialogOpen = () => openDialogs.length > 0;

// ---------------- dates: one format everywhere ----------------
// A time is seconds since 1970 (the API's), milliseconds, an ISO text or a Date. Shown as "20 Nov, 14:05"
// this year and "20 Nov 2025, 14:05" any other year (the reader's own language and clock).

export function toDate(v) {
  if (v == null || v === "") return null;
  if (v instanceof Date) return Number.isNaN(v.getTime()) ? null : v;
  const d = typeof v === "number" ? new Date(v < 1e11 ? v * 1000 : v) : new Date(/^\d+(\.\d+)?$/.test(String(v)) ? Number(v) * 1000 : v);
  return Number.isNaN(d.getTime()) ? null : d;
}

// A shown text that sorts by a number (a date by its time, a duration by its seconds): it reads as the text
// everywhere ("" + it, esc(it)); a sortable table column sorts by its key.
const keyed = (text, key) => Object.assign(new String(text), { sortKey: key });

const dateParts = (d) => ({ day: "numeric", month: "short", ...(d.getFullYear() === new Date().getFullYear() ? {} : { year: "numeric" }) });

export function when(ts) {
  const d = toDate(ts);
  if (!d || !ts) return "—";
  return keyed(d.toLocaleString(undefined, { ...dateParts(d), hour: "2-digit", minute: "2-digit" }), d.getTime());
}

// The day only ("20 Nov", "20 Nov 2025").
export function day(ts) {
  const d = toDate(ts);
  return d ? keyed(d.toLocaleDateString(undefined, dateParts(d)), d.getTime()) : "—";
}

// How long ago, up to a month; older, the date (a count of days that large is hard to read).
export function ago(ts) {
  const d = toDate(ts);
  if (!d || !ts) return "—";
  const s = Math.max(0, (Date.now() - d.getTime()) / 1000);
  const text = s < 60 ? `${Math.round(s)}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago`
    : s < 30 * 86400 ? `${Math.round(s / 86400)}d ago` : String(day(d));
  return keyed(text, d.getTime());
}

export function duration(a, b) {
  if (!a) return "—";
  const s = (b || Date.now() / 1000) - a;
  return keyed(clock(s), s);
}

// Seconds as "42s", "2m 54s", "1h 5m".
function clock(seconds) {
  let s = Math.round(seconds);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60); s %= 60;
  if (m < 60) return `${m}m ${s}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

export const secs = (v) => (v == null ? "—" : keyed(v < 60 ? `${Number(v).toFixed(1)}s` : clock(v), Number(v)));

export function bytes(n) {
  if (n == null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

// ---------------- tables, sortable ----------------
// A column sorts by a click on its heading (or Enter / Space on it): text and number columns (value or key) by
// default, a column drawn as HTML when it gives sort: (row) => value; sort: false turns it off.
// Two ways: without the sort option the table sorts its own rows in the page (listeners on them stay);
// with sort: "<column id>" or "-<column id>" (descending) the caller sorts (sortRows) - a paged list sorts
// every row, not only the page shown - and redraws on the "qeip:sort" event (detail.sort) the table sends.

const slug = (s) => String(s).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
export const columnId = (c, i) => c.id || c.key || (c.label ? slug(c.label) : `c${i}`);
const sortable = (c) => !!c.label && c.sort !== false && (typeof c.sort === "function" || !!c.value || !!c.key);
const sortValue = (c, r) => {
  const v = typeof c.sort === "function" ? c.sort(r) : c.value ? c.value(r) : r[c.key];
  return v instanceof String ? (v.sortKey ?? String(v)) : v;
};
const blank = (v) => v == null || v === "" || v === "—";

function compare(a, b) {
  if (typeof a === "number" && typeof b === "number") return a - b;
  const na = Number(a), nb = Number(b);
  if (Number.isFinite(na) && Number.isFinite(nb)) return na - nb;
  return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
}

// rows sorted by sort ("<id>" or "-<id>"); empty values last either way, equal ones in their first order
export function sortRows(columns, rows, sort) {
  if (!sort) return rows;
  const desc = sort.startsWith("-");
  const id = desc ? sort.slice(1) : sort;
  const c = columns.find((col, i) => col && columnId(col, i) === id);
  if (!c || !sortable(c)) return rows;
  return rows.map((r, i) => [sortValue(c, r), i, r]).sort((x, y) => {
    const bx = blank(x[0]), by = blank(y[0]);
    if (bx || by) return (bx - by) || x[1] - y[1];
    return (desc ? -compare(x[0], y[0]) : compare(x[0], y[0])) || x[1] - y[1];
  }).map((x) => x[2]);
}

// sortParam: a table sorted in the page keeps its sort in the address under this name (?sort=-when): drawn again
// or opened from a shared link, it is sorted the same way. columns: the storage key of the table's column chooser.
export function table(columns, rows, { empty = "Nothing yet.", rowAttr, sort, sortParam = null, columns: chooser = null } = {}) {
  if (!rows.length) return `<div class="empty">${empty}</div>`;
  // sort: false - the rows are one page of a list the server orders: sorting that page alone would mislead
  const controlled = sort !== undefined && sort !== false;
  const on = sort !== false && (rows.length > 1 || controlled) ? columns.map(sortable) : columns.map(() => false);
  if (!controlled && sort !== false && sortParam) {
    const asked = hashQuery().get(sortParam) || "";
    const id = asked.replace(/^-/, "");
    if (asked && columns.some((c, i) => on[i] && columnId(c, i) === id)) { sort = asked; rows = sortRows(columns, rows, asked); }
  }
  const cur = sort ? sort.replace(/^-/, "") : null;
  const hidden = chooser ? hiddenColumns(chooser) : [];
  const ids = columns.map(columnId);
  const off = (i) => i > 0 && !!columns[i].label && hidden.includes(ids[i]);      // the first column always shows
  const cell = (i) => `${chooser ? ` data-col="${esc(ids[i])}"` : ""}${off(i) ? " hidden" : ""}`;
  const head = columns.map((c, i) => {
    const id = ids[i];
    const state = cur === id ? (sort.startsWith("-") ? "descending" : "ascending") : null;
    const title = c.title ? ` title="${esc(c.title)}"` : "";
    if (!on[i]) return `<th scope="col" class="${c.cls || ""}"${title}${cell(i)}>${esc(c.label)}</th>`;
    return `<th scope="col" class="${c.cls || ""} sortable"${state ? ` aria-sort="${state}"` : ""}${title}${cell(i)}><button type="button" class="thsort" data-sort-col="${esc(id)}">${esc(c.label)}<span class="sortmark" aria-hidden="true"></span></button></th>`;
  }).join("");
  const body = rows.map((r, i) => `<tr ${rowAttr ? rowAttr(r, i) : ""}>${columns.map((c, k) => {
    const sv = on[k] && !controlled ? sortValue(c, r) : undefined;
    return `<td class="${c.cls || ""}"${cell(k)}${sv !== undefined ? ` data-sv="${esc(blank(sv) ? "" : sv)}"` : ""}>${c.html ? c.html(r) : esc(c.value ? c.value(r) : r[c.key])}</td>`;
  }).join("")}</tr>`).join("");
  const attrs = controlled ? ` data-sort-ctl="${esc(sort || "")}"`
    : `${sortParam ? ` data-sort-param="${esc(sortParam)}"` : ""}${sort ? ` data-sort="${esc(sort)}"` : ""}`;
  return `${chooser ? columnChooser(chooser, columns, ids, hidden) : ""}<div class="tw"${attrs}${chooser ? ` data-cols="${esc(chooser)}"` : ""}><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

// ---- the column chooser of a wide table: the columns a person hides, remembered for that person ----

// per person: the signed-in person's own choice (on this browser); sign-in off, the browser's
const columnsKey = (key) => `qeip.cols.${access.user ? access.user.name : "local"}.${key}`;

export function hiddenColumns(key) {
  try {
    const v = JSON.parse(storage(columnsKey(key)) || "[]");
    return Array.isArray(v) ? v.map(String) : [];
  } catch (e) { return []; }
}

let chooserSeq = 0;
function columnChooser(key, columns, ids, hidden) {
  const id = `cols-${++chooserSeq}`;
  const items = columns.map((c, i) => (i > 0 && c.label ? `<label class="check"><input type="checkbox" data-colpick="${esc(ids[i])}"
    ${hidden.includes(ids[i]) ? "" : "checked"}> ${esc(c.label)}</label>` : "")).join("");
  return `<details class="colpick noprint" data-cols-for="${esc(key)}"><summary class="btn sm" aria-controls="${id}">Columns${hidden.length
    ? ` <span class="muted">(${hidden.filter((h) => ids.includes(h)).length} hidden)</span>` : ""}</summary>
    <div class="colmenu" id="${id}" role="group" aria-label="Columns shown">${items}</div></details>`;
}

// a column ticked or unticked: its cells show or hide in every table of that chooser on the screen, and the choice is kept
document.addEventListener("change", (e) => {
  const box = e.target.closest && e.target.closest("input[data-colpick]");
  if (!box) return;
  const menu = box.closest("[data-cols-for]");
  const key = menu.dataset.colsFor;
  const id = box.dataset.colpick;
  const hidden = new Set(hiddenColumns(key));
  if (box.checked) hidden.delete(id); else hidden.add(id);
  storage(columnsKey(key), JSON.stringify([...hidden]));
  $$(`.tw[data-cols="${CSS.escape(key)}"] [data-col="${CSS.escape(id)}"]`).forEach((cellEl) => { cellEl.hidden = !box.checked; });
  const count = $$("input[data-colpick]", menu).filter((x) => !x.checked).length;
  menu.querySelector("summary").innerHTML = `Columns${count ? ` <span class="muted">(${count} hidden)</span>` : ""}`;
});

// a click on a sortable heading: ascending first, then the other way
document.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest("button.thsort");
  if (!b) return;
  const th = b.closest("th"), tbl = th.closest("table"), tw = tbl.closest(".tw") || tbl.parentElement;
  const id = b.dataset.sortCol;
  const cur = tw.dataset.sortCtl !== undefined ? tw.dataset.sortCtl : tw.dataset.sort || "";
  const next = cur === id ? `-${id}` : id;
  if (tw.dataset.sortCtl !== undefined) {
    const host = (tw.closest("[data-list-state]") || tw).parentElement;      // a list block redraws inside its box
    tw.dispatchEvent(new CustomEvent("qeip:sort", { bubbles: true, detail: { sort: next } }));
    const again = host && host.querySelector(`button.thsort[data-sort-col="${CSS.escape(id)}"]`);
    if (again) again.focus();          // the caller drew the table again: the focus stays on the heading
    return;
  }
  const col = th.cellIndex, desc = next.startsWith("-");
  const body = tbl.tBodies[0];
  const keyed = [...body.rows].map((tr, i) => [tr.cells[col] ? tr.cells[col].dataset.sv : "", i, tr]);
  keyed.sort((x, y) => {
    const bx = blank(x[0]), by = blank(y[0]);
    if (bx || by) return (bx - by) || x[1] - y[1];
    return (desc ? -compare(x[0], y[0]) : compare(x[0], y[0])) || x[1] - y[1];
  });
  keyed.forEach(([, , tr]) => body.appendChild(tr));
  tw.dataset.sort = next;
  $$("th", tbl.tHead).forEach((h) => h.removeAttribute("aria-sort"));
  th.setAttribute("aria-sort", desc ? "descending" : "ascending");
  if (tw.dataset.sortParam) setHashQuery({ [tw.dataset.sortParam]: next });
});

// An open column chooser closes on a click beside it, or Escape.
document.addEventListener("click", (e) => {
  $$("details.colpick[open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  const d = e.target.closest && e.target.closest("details.colpick[open]");
  if (d) { e.preventDefault(); d.open = false; d.querySelector("summary").focus(); }
});

export function kvlist(pairs) {
  return `<dl class="kvlist">${pairs.filter((p) => p).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>`;
}

export function fileLink(path, label) {
  if (!path) return "—";
  return `<a href="#/file?path=${encodeURIComponent(path)}">${esc(label || path)}</a>`;
}

export function rawLink(path, label) {
  return `<a href="/api/raw?path=${encodeURIComponent(path)}" target="_blank" rel="noopener">${esc(label || path)}</a>`;
}


// ---------------- paging ----------------

// Rows a page: 10 fits a laptop screen with filters and a pager; the viewer may choose more
// (remembered per list, under its storage key).
export const PAGE_SIZES = [10, 25, 50, 100];
export function pageSize(key) {
  const n = Number(storage(key));
  return PAGE_SIZES.includes(n) ? n : PAGE_SIZES[0];
}

// The one pager of every list (Previous / Next, "1-10 of 431", rows a page), for rows in the page (paged) and
// for rows the server pages (pager with its total). key: the storage key of the viewer's rows-a-page choice.
// more: the list holds only the newest rows of a longer history - its last page offers "Load older" (more()).
export function pager({ total, offset, count, key, draw, more = null }) {
  const size = pageSize(key);
  const sizes = `<label class="small muted nowrap">Rows <select data-size aria-label="Rows a page">${PAGE_SIZES.map((n) =>
    `<option ${n === size ? "selected" : ""}>${n}</option>`).join("")}</select></label>`;
  const last = offset + size >= total;
  const older = more && last ? `<button class="btn sm" data-more title="This list shows the newest ${total}">Load older</button>` : "";
  const html = !total ? "" : `<span class="pager noprint">${total > size ? `
      <button class="btn sm" data-prev ${offset ? "" : "disabled"}>Previous</button>
      <span class="small muted nowrap">${offset + 1}–${offset + count} of ${total}${more ? "+" : ""}</span>
      <button class="btn sm" data-next ${last ? "disabled" : ""}>Next</button>`
    : `<span class="small muted nowrap">${total} of ${total}${more ? "+" : ""}</span>`}${older}${total > PAGE_SIZES[0] ? sizes : ""}</span>`;
  return { html, wire: (box) => {
    $$("[data-prev]", box).forEach((b) => b.addEventListener("click", () => draw(Math.max(0, offset - size))));
    $$("[data-next]", box).forEach((b) => b.addEventListener("click", () => draw(offset + size)));
    $$("[data-more]", box).forEach((b) => b.addEventListener("click", () => { b.disabled = true; more(); }));
    $$("[data-size]", box).forEach((b) => b.addEventListener("change", () => {
      storage(key, b.value);
      draw(Math.floor(offset / Number(b.value)) * Number(b.value));
    }));
  } };
}

// Rows `offset`.. of `rows`, and the pager to show above and below them.
export function paged(rows, offset, draw, key, { more = null } = {}) {
  const shown = rows.slice(offset, offset + pageSize(key));
  const p = pager({ total: rows.length, offset, count: shown.length, key, draw, more });
  return { shown, pager: p.html, wire: p.wire };
}

// ---------------- a list's state in the address ----------------
// A list keeps its filter, sort and tab in the address's query (#/section/item?q=…&sort=-started): Back and a
// shared link show the list as it was. The address is replaced, not added to (no new history entry a
// keystroke); a list may also remember its state in the browser for the next visit (storageKey).

export function hashQuery() {
  const i = location.hash.indexOf("?");
  return new URLSearchParams(i < 0 ? "" : location.hash.slice(i + 1));
}

// changes: { name: value }; an empty value (null, "", undefined) leaves the name out. only: the screen's
// address without its query: nothing is written when the person has gone to another screen since.
export function setHashQuery(changes, only = null) {
  const [path] = location.hash.split("?");
  if (!path || path === "#/" || (only !== null && path !== only)) return;
  const q = hashQuery();
  Object.entries(changes).forEach(([k, v]) => { if (v == null || v === "") q.delete(k); else q.set(k, String(v)); });
  const text = q.toString();
  const next = path + (text ? `?${text}` : "");
  if (next === location.hash) return;
  history.replaceState(history.state, "", next);
  document.dispatchEvent(new CustomEvent("qeip:hash-replaced"));
}

// defaults: { name: default value } - the list's state is the address's values when it names any of them, else
// the remembered ones, else the defaults. save() writes the state back (address and browser).
// remember: the names kept in the browser for the next visit (default: all; a page number is not one).
// prefix: a screen with several lists names each one's values apart in the address (?site.q=…&used.test=…).
// within: the state is written while the address starts with it (a screen whose address names what is picked on
// it, #/asb/keywords/<keyword>); by default only while it is the address the list was drawn on.
export function urlState(defaults, storageKey = null, { remember = null, prefix = "", within = null } = {}) {
  const path = location.hash.split("?")[0];
  const q = hashQuery();
  const kept = remember || Object.keys(defaults);
  let saved = {};
  if (storageKey) { try { saved = JSON.parse(storage(storageKey) || "{}") || {}; } catch (e) { saved = {}; } }
  const fromAddress = Object.keys(defaults).some((k) => q.has(prefix + k));
  const state = {};
  Object.entries(defaults).forEach(([k, d]) => {
    state[k] = fromAddress ? (q.has(prefix + k) ? q.get(prefix + k) : d) : kept.includes(k) && typeof saved[k] === "string" ? saved[k] : d;
  });
  const save = () => {
    if (storageKey) storage(storageKey, JSON.stringify(Object.fromEntries(kept.map((k) => [k, state[k]]))));
    const now = location.hash.split("?")[0];
    const only = within && (now === within || now.startsWith(`${within}/`)) ? now : path;
    setHashQuery(Object.fromEntries(Object.entries(state).map(([k, v]) => [prefix + k, v === defaults[k] ? null : v])), only);
  };
  return { state, save };
}

// A paged list's page number in its state (state.page, "1" first), as the offset of its first row, and back
// (key: the storage key of its rows-a-page choice).
export const pageOffset = (state, key) => Math.max(0, (Number(state.page) || 1) - 1) * pageSize(key);
export const pageNumber = (offset, key) => String(Math.floor(offset / pageSize(key)) + 1);
// an offset past the end of `total` rows (a page number from an old link): the last page's
export const lastPage = (offset, total, key) => (!total ? 0 : offset < total ? offset
  : Math.floor((total - 1) / pageSize(key)) * pageSize(key));

// A list that sorts its rows itself (sortRows(columns, rows, state.sort), its table drawn with sort: state.sort):
// a click on a heading sorts every row (not only the page shown), keeps the sort in the address and draws the
// list again from its first page (redraw(0)).
export function onSort(box, state, save, redraw) {
  box.addEventListener("qeip:sort", (e) => {
    e.stopPropagation();
    state.sort = e.detail.sort;
    if ("page" in state) state.page = "1";
    save();
    redraw(0);
  });
}

// ---------------- keyboard and screen readers, for every screen ----------------
// Tabs, segmented buttons and blocked links are marked up by the screens in many ways (a class "on", a link
// without an address): one pass here gives them their roles and states, so no screen has to.

function markStates(root = document.body) {
  $$(".tabs", root).forEach((bar) => {
    const items = $$(":scope > a, :scope > button", bar);
    let tabs = 0;
    items.forEach((a) => {
      const on = a.classList.contains("on") || a.classList.contains("primary");
      const href = a.getAttribute("href");
      const inPlace = a.tagName === "BUTTON" || !href || href === "#";
      if (inPlace || a.getAttribute("role") === "tab") {
        tabs += 1;
        if (a.getAttribute("role") !== "tab") a.setAttribute("role", "tab");
        if (a.getAttribute("aria-selected") !== String(on)) a.setAttribute("aria-selected", String(on));
        if (a.tagName === "A" && !a.hasAttribute("tabindex")) a.tabIndex = 0;
      } else if (on) {
        if (a.getAttribute("aria-current") !== "page") a.setAttribute("aria-current", "page");
      } else if (a.hasAttribute("aria-current")) a.removeAttribute("aria-current");
    });
    if (tabs && bar.getAttribute("role") !== "tablist") bar.setAttribute("role", "tablist");
  });
  $$(".seg > button, button.chip.toggle", root).forEach((b) => {
    const on = String(b.classList.contains("on"));
    const attr = b.getAttribute("role") === "tab" ? "aria-selected" : "aria-pressed";
    if (b.getAttribute(attr) !== on) b.setAttribute(attr, on);
  });
}

let marking = false;
new MutationObserver(() => {
  if (marking) return;
  marking = true;
  queueMicrotask(() => { marking = false; markStates(); });
}).observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ["class"] });

// Enter or Space on a tab that is a link without an address chooses it; Left / Right move between tabs.
document.addEventListener("keydown", (e) => {
  const tab = e.target.closest && e.target.closest('[role="tab"]');
  if (!tab || e.altKey || e.ctrlKey || e.metaKey) return;
  if ((e.key === "Enter" || e.key === " ") && tab.tagName === "A") { e.preventDefault(); tab.click(); return; }
  if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
    const list = $$('[role="tab"]', tab.closest('[role="tablist"]') || tab.parentElement);
    const next = list[(list.indexOf(tab) + (e.key === "ArrowRight" ? 1 : list.length - 1)) % list.length];
    if (next) { e.preventDefault(); next.focus(); }
  }
});

// A link shown as blocked (the person's role does not allow it) does nothing, by mouse or by keyboard.
document.addEventListener("click", (e) => {
  const blocked = e.target.closest && e.target.closest('a.no-perm, a[aria-disabled="true"]');
  if (blocked) { e.preventDefault(); e.stopImmediatePropagation(); }
}, true);

export function storage(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key);
    localStorage.setItem(key, value);
  } catch (e) { /* storage may be blocked */ }
  return null;
}
