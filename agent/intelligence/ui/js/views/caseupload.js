// Test cases: upload from CSV or Excel - read, reviewed test by test, then saved.

import { api, esc, pill, table, toast, errorText, $, $$, scope } from "../ui.js";
import { caseForm } from "./caseform.js";

const enc = encodeURIComponent;

// ---------------- upload ----------------

export async function upload(page) {
  page.innerHTML = `<p class="noprint"><a href="#/build/cases">← Test cases</a></p>
    <h1>Upload test cases</h1><p class="sub">CSV or Excel: one row per step, or one row per test with numbered steps</p>
    <div class="card"><div class="toolbar">
      <input type="file" data-file accept=".csv,.xlsx,.xlsm">
      <button class="btn primary" data-read disabled>Read file</button>
      <span class="muted small">Template: <a href="/api/testcases/template?format=xlsx">Excel</a> · <a href="/api/testcases/template?format=csv">CSV</a></span></div>
      <p class="muted small" style="margin:8px 0 0">Columns are found by their names (Test Case Name, Objective, Pre-Condition, Step, Test Data, Expected Result and the usual variants).
      A Test Data value is added to its step as ||value||. Nothing is saved until you import.</p></div>
    <div data-review></div>`;
  const input = $("[data-file]", page);
  input.addEventListener("change", () => { $("[data-read]", page).disabled = !input.files.length; });
  $("[data-read]", page).addEventListener("click", async () => {
    const file = input.files[0];
    if (!file) return;
    const box = $("[data-review]", page);
    box.innerHTML = '<span class="spin"></span>';
    try {
      const content = await fileBase64(file);
      // Read again with a column mapping (4.4.9) from the review's Columns panel.
      const read = async (mapping, remember) => {
        try {
          const res = await api("/api/testcases/upload", { method: "POST", body: { filename: file.name, content, mapping, remember } });
          review(box, res, read);
        } catch (e) { toast(errorText(e), "bad"); }
      };
      const res = await api("/api/testcases/upload", { method: "POST", body: { filename: file.name, content } });
      review(box, res, read);
    } catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
  });
}

function fileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

// Columns panel (4.4.9): each column of a sheet and the field it is read as; change them and read again.
function columnsPanel(res) {
  const options = (field) => `<option value="">— not read —</option>` + res.fields.map((f) =>
    `<option value="${esc(f.field)}" ${f.field === field ? "selected" : ""}>${esc(f.label)}</option>`).join("");
  return res.sheets.filter((s) => (s.headers || []).length).map((s) => {
    const unread = s.headers.filter((h) => !h.field).length;
    return `<details class="card" data-sheet="${esc(s.sheet)}" ${s.skipped || unread ? "open" : ""}>
      <summary><b>Columns of ${esc(s.sheet)}</b> <span class="muted small">${s.skipped ? "not recognised: map them to read the sheet"
        : `${s.headers.length - unread} of ${s.headers.length} read`}${s.mapping_used === "remembered" ? " · remembered mapping applied" : ""}</span></summary>
      ${table([{ label: "Column in the file", value: (h) => h.header },
        { label: "Read as", html: (h) => `<select data-col="${esc(h.header)}">${options(h.field)}</select>` }], s.headers)}
      <div class="toolbar"><button class="btn" data-reread>Read again with these columns</button>
        <label class="check"><input type="checkbox" data-remember checked> Remember for files with these columns</label></div></details>`;
  }).join("");
}

function review(box, res, read) {
  const sheets = res.sheets.map((s) => s.skipped ? `${esc(s.sheet)}: skipped (${esc(s.skipped)})`
    : `${esc(s.sheet)}: ${s.tests} tests, ${s.steps} steps (header row ${s.header_row})`).join("<br>");
  const bindColumns = () => $$("[data-sheet]", box).forEach((panel) => $("[data-reread]", panel).addEventListener("click", () => {
    const mapping = {};
    $$("[data-sheet]", box).forEach((p) => {
      const cols = {};
      $$("[data-col]", p).forEach((sel) => { cols[sel.dataset.col] = sel.value || null; });
      if (p === panel || Object.values(cols).some((f) => f === "steps" || f === "script")) mapping[p.dataset.sheet] = cols;
    });
    read(mapping, $("[data-remember]", panel).checked);
  }));
  if (!res.tests.length) {
    box.innerHTML = `<div class="card"><div class="empty">No test cases found.</div><p class="small">${sheets}</p></div>${columnsPanel(res)}`;
    bindColumns();
    return;
  }
  box.innerHTML = `<div class="card"><p class="small">${sheets}</p>
      <div class="toolbar"><button data-perm="build.cases" class="btn primary" data-import>Import selected</button><span class="muted small" data-summary></span></div></div>
    ${columnsPanel(res)}
    ${res.tests.map((t) => `<div class="card" data-test="${t.key}">
      <div class="toolbar">
        <label class="check"><input type="checkbox" data-pick ${t.problems.length ? "" : "checked"}> Import</label>
        <label>Name<input data-tname value="${esc(t.name)}" size="34"></label>
        ${t.exists ? '<label class="check"><input type="checkbox" data-over> Replace the existing test</label>' : ""}
        <span class="muted small">${esc(t.source.sheet)} rows ${t.source.rows[0]}–${t.source.rows[1]}${t.source.id ? ` · ${esc(t.source.id)}` : ""}</span>
        <span data-state role="status" aria-live="polite"></span>
        <button class="btn ghost sm right" data-toggle>Show steps</button></div>
      ${t.notes.length ? `<div class="note warn small" style="margin:8px 0 0">${t.notes.map(esc).join("<br>")}</div>` : ""}
      <div data-form hidden style="margin-top:10px"></div></div>`).join("")}`;
  const forms = {};
  const problems = {};
  res.tests.forEach((t) => {
    const card = $(`[data-test="${t.key}"]`, box);
    problems[t.key] = t.problems;
    const paint = () => {
      $("[data-state]", card).innerHTML = problems[t.key].length
        ? `<span class="badge" style="color:var(--bad-text);border-color:var(--bad)">${problems[t.key].length} to fix</span>` : pill("OK");
    };
    paint();
    const formBox = $("[data-form]", card);
    const open = () => {
      formBox.hidden = false;
      $("[data-toggle]", card).textContent = "Hide steps";
      if (!forms[t.key]) {
        forms[t.key] = caseForm(formBox, { ...t.test_case, steps: t.steps }, {
          onChange: (p) => { problems[t.key] = p; paint(); },
        });
      }
    };
    $("[data-toggle]", card).addEventListener("click", () => {
      if (formBox.hidden) open(); else { formBox.hidden = true; $("[data-toggle]", card).textContent = "Show steps"; }
    });
    if (t.problems.length) open();
  });

  bindColumns();
  $("[data-import]", box).addEventListener("click", async () => {
    let done = 0;
    const failed = [];
    for (const t of res.tests) {
      const card = $(`[data-test="${t.key}"]`, box);
      if (!$("[data-pick]", card).checked) continue;
      const name = $("[data-tname]", card).value.trim();
      const body = forms[t.key] ? forms[t.key].value() : t.test_case;
      const replace = t.exists && $("[data-over]", card) && $("[data-over]", card).checked;
      try {
        if (t.exists && !replace) throw new Error("exists: rename it or tick Replace");
        if (replace) await api(`/api/testcases/${enc(name)}`, { method: "PUT", body });
        else await api("/api/testcases", { method: "POST", body: { ...body, name, app: scope.app } });
        $("[data-pick]", card).checked = false;
        $("[data-state]", card).innerHTML = pill("SAVED");
        done += 1;
      } catch (e) { failed.push(`${name}: ${errorText(e)}`); }
    }
    $("[data-summary]", box).textContent = `${done} imported${failed.length ? `, ${failed.length} not imported` : ""}`;
    if (failed.length) toast(failed.join(" · "), "bad"); else if (done) toast(`${done} test case(s) imported`, "ok");
  });
}
