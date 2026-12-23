// Shared by the list screens (ARC-62): the text search every list repeated by hand, and listBlock, a table with its
// loading, error and empty states, sort and pages.
import { esc, table, sortRows, paged, pageSize, errorText, $ } from "./ui.js";

// textMatch(query, ...fields): true when the query is empty, or any field contains it (case-insensitive, trimmed).
// Pass one joined string to let a phrase match across two columns.

export function textMatch(query, ...fields) {
  const q = String(query ?? "").trim().toLowerCase();
  return !q || fields.some((f) => String(f ?? "").toLowerCase().includes(q));
}

// box: where it is drawn. columns: ui.js table() columns (or a function that returns them, when they change). empty: the words for no rows (or a function of the loaded
// rows that returns them: a filter may leave none). key: the storage key of the viewer's rows-a-page choice.
// Rows come from load: async () => the rows, or from rows: [...] the screen already holds (drawn at once; setRows
// replaces them). A load that fails shows its message with a "Try again" button; reload() loads again; fail(error,
// again) shows that state for a screen that loads in its own way.
// Optional: filter(rows) -> the rows to list (a screen's search and choices; call redraw(0) after they change);
// sort and offset: where the list starts; onState({sort, offset, rows}) tells the screen what was drawn (to keep
// it in the address); render(shown, {sort, empty}) draws a page of rows in place of a table (a list that is not a
// table); tableOptions: more table() options; pagerSlot: an element that also holds the pager (above the list);
// pagerBelow: false leaves the pager below out; more (or getMore, asked at each draw): the pager's "Load older"; footer(rows, offset) -> html after
// the list; after(box, rows, shown): wires what a row holds, after each draw.
// download: a file name; the list then offers "Download CSV" and "Download JSON" of the rows it shows (filtered and
// sorted, every page of them), with the columns it shows: what the screen shows and no more (FEA-07).
// Marks (for tests and scripts): data-list-state = loading | error | empty | rows.
export function listBlock(box, { load = null, rows: given = null, columns, empty = "Nothing yet.", key, after = null, filter = null,
  sort: sort0 = "", offset: offset0 = 0, onState = null, render = null, tableOptions = {}, pagerSlot = null, pagerBelow = true,
  more = null, getMore = null, footer = null, download = null }) {
  let rows = given || [], sort = sort0, offset = offset0;
  const draw = (at = offset) => {
    offset = at;
    const size = pageSize(key);
    const all = filter ? filter(rows) : rows;
    const cols = typeof columns === "function" ? columns() : columns;
    const sorted = cols ? sortRows(cols, all, sort) : all;
    if (offset >= sorted.length && sorted.length) offset = Math.floor((sorted.length - 1) / size) * size;
    if (offset < 0 || !sorted.length) offset = 0;
    if (onState) onState({ sort, offset, rows: sorted });
    if (pagerSlot) pagerSlot.innerHTML = "";
    if (!sorted.length) {
      box.innerHTML = `<div class="empty" data-list-state="empty">${typeof empty === "function" ? empty(rows) : empty}</div>`;
      if (after) after(box, sorted, []);
      return;
    }
    const { shown, pager, wire } = paged(sorted, offset, draw, key, { more: getMore ? getMore() : more });
    const words = typeof empty === "function" ? empty(rows) : empty;
    const body = render ? render(shown, { sort, empty: words }) : table(cols, shown, { sort, empty: words, ...tableOptions });
    box.innerHTML = `<div data-list-state="rows">${body}
      ${pager && pagerBelow ? `<div class="toolbar small noprint" style="margin-top:6px">${pager}</div>` : ""}${footer ? footer(sorted, offset) : ""}${download ? downloadBar() : ""}</div>`;
    wire(box);
    if (download) wireDownload(box, cols, sorted, download);
    if (pagerSlot) { pagerSlot.innerHTML = pager; wire(pagerSlot); }
    if (after) after(box, sorted, shown);
  };
  box.addEventListener("qeip:sort", (e) => { sort = e.detail.sort; draw(0); });
  // the error state: the message, and a button that runs again
  function fail(e, again) {
    box.innerHTML = `<div class="note bad" data-list-state="error">${esc(errorText(e))}
      <button class="btn sm" data-retry style="margin-left:8px">Try again</button></div>`;
    $("[data-retry]", box).addEventListener("click", again);
  }
  async function reload() {
    box.innerHTML = `<div class="empty" data-list-state="loading"><span class="spin"></span> Loading…</div>`;
    try { rows = await load(); }
    catch (e) {
      if (box.isConnected) fail(e, reload);
      return;
    }
    if (box.isConnected) draw(0);
  }
  if (given) draw();
  return { reload, fail, redraw: (at = offset) => draw(at), setRows: (r, at = offset) => { rows = r; draw(at); }, rows: () => rows,
    state: () => ({ sort, offset }) };
}

// ---- download (FEA-07): the rows a list shows, as a file ----

const downloadBar = () => `<div class="toolbar small noprint" style="margin-top:6px" data-download>
  <button type="button" class="btn sm" data-dl="csv">Download CSV</button><button type="button" class="btn sm" data-dl="json">Download JSON</button></div>`;

// The cells a column shows as text: its value, else its key; a column that only draws html (a button) is left out.
export function exportColumns(cols) {
  return (cols || []).filter((c) => c && c.label && (c.value || c.key));
}
const cellOf = (c, r) => (c.value ? c.value(r) : r[c.key]);
const plain = (v) => (v == null ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

// CSV: a cell that starts with = + - @ is made text (a spreadsheet would run it as a formula).
export function rowsToCsv(cols, rows) {
  const q = (v) => {
    let t = plain(v);
    if (/^[=+\-@\t\r]/.test(t)) t = `'${t}`;
    return /[",\r\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
  };
  const head = exportColumns(cols);
  return [head.map((c) => q(c.label)).join(","), ...rows.map((r) => head.map((c) => q(cellOf(c, r))).join(","))].join("\r\n") + "\r\n";
}

export function rowsToJson(cols, rows) {
  const head = exportColumns(cols);
  return JSON.stringify(rows.map((r) => Object.fromEntries(head.map((c) => [c.label, cellOf(c, r) ?? null]))), null, 2);
}

export function saveFile(text, filename, type) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type })); a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

function wireDownload(box, cols, rows, name) {
  box.querySelectorAll("[data-dl]").forEach((b) => b.addEventListener("click", () => {
    const csv = b.dataset.dl === "csv";
    saveFile(csv ? rowsToCsv(cols, rows) : rowsToJson(cols, rows), `${name}.${csv ? "csv" : "json"}`,
      csv ? "text/csv;charset=utf-8" : "application/json");
  }));
}
