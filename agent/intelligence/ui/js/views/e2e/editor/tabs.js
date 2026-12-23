// Scenario editor: The tabs, the versions and links, and the body each tab draws.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { api, can, esc, table, toast, confirmDialog, errorText, $, $$ } from "../../../ui.js";
import { API, FLOW, TABS, TAB_PERM, enc, links } from "../shared.js";

export function installTabs(E) {
  const { page, ctx, name, home, st, byId, H } = E;
  const save = (...a) => E.save(...a);
  const unsaved = (...a) => E.unsaved(...a);
  const renderPicker = (...a) => E.renderPicker(...a);
  const renderPalette = (...a) => E.renderPalette(...a);
  const renderSteps = (...a) => E.renderSteps(...a);
  const renderFlow = (...a) => E.renderFlow(...a);
  const share = (...a) => E.share(...a);
  const renderData = (...a) => E.renderData(...a);
  const renderRun = (...a) => E.renderRun(...a);

  // ---------------- tabs ----------------

  function renderTabs() {
    $("[data-tabs]", page).innerHTML = TABS.filter(([t]) => !TAB_PERM[t] || can(TAB_PERM[t])).map(([t, l]) => `<a href="${home}/${enc(name)}/${t}" data-t="${t}" class="${t === st.tab ? "on" : ""}">${esc(l)}</a>`).join("");
    $$("[data-t]", page).forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault(); st.tab = a.dataset.t; history.replaceState(null, "", a.getAttribute("href")); renderTabs(); renderBody();
    }));
  }

  // ---------------- versions and links (GAP-27): every save kept, compared and put back; requirements and defects
  async function renderHistory(box) {
    box.innerHTML = '<div class="card" style="margin-top:12px"><span class="spin"></span></div>';
    let v, cur;
    try { [v, cur] = await Promise.all([api(`${API}/scenarios/${enc(name)}/versions`), api(`${API}/scenarios/${enc(name)}`)]); }
    catch (e) { box.innerHTML = `<div class="card" style="margin-top:12px"><div class="empty">${esc(errorText(e))}</div></div>`; return; }
    const linkList = (kind, label, hint) => `<div><${H}>${label}</${H}><p class="small muted">${hint}</p>
      ${(cur[kind] || []).length ? `<ul class="small">${cur[kind].map((l, i) => `<li>${l.url ? `<a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.id)}</a>` : esc(l.id)}${l.title ? ` · ${esc(l.title)}` : ""}
        <button data-perm="asb.scenario" class="btn sm" data-unlink="${kind}" data-i="${i}" aria-label="Remove ${esc(l.id)}">✕</button></li>`).join("")}</ul>` : '<p class="small muted">None yet.</p>'}
      <div class="toolbar"><input data-lid="${kind}" placeholder="Id" aria-label="${label}: id" style="width:9em"><input data-lurl="${kind}" placeholder="Address (https://…)" aria-label="${label}: address">
        <input data-ltitle="${kind}" placeholder="Title (optional)" aria-label="${label}: title"><button data-perm="asb.scenario" class="btn sm" data-link="${kind}">Add</button></div></div>`;
    box.innerHTML = `<div class="card" style="margin-top:12px"><div class="grid g2">
        ${linkList("requirements", "Requirements", "What this scenario covers: each one links to its place in your requirements tool.")}
        ${linkList("defects", "Defects", "Defects this scenario found or follows: each one links to your defect tracker.")}</div>
        <details style="margin-top:8px"><summary class="small">Advanced: running scenarios at the same time</summary>
        <label class="check small" style="margin-top:8px"><input type="checkbox" data-perm="asb.scenario" data-indep ${cur.independent ? "checked" : ""}>
          Can run at the same time as other scenarios: it uses no desktop, window or test data that they use, so a run of several scenarios may run it alongside them</label>
        <div class="toolbar small" style="margin-top:8px"><label>Test data rows <select data-take aria-label="How a run holds its test data rows">
            <option value="the rows it runs">each run holds the rows it runs</option>
            <option value="one free row" ${(cur.data_reservation || {}).take === "one free row" ? "selected" : ""}>each run takes one row no other run holds</option></select></label>
          <label>Rows shared with <input data-pool value="${esc((cur.data_reservation || {}).pool || "")}" placeholder="only this scenario" aria-label="Name of the group of scenarios that share test data rows" size="14"></label>
          <button data-perm="asb.scenario" class="btn sm" data-savetake>Save</button></div>
        <p class="small muted">A row a run holds is not used by another run until it ends. Scenarios given the same group name share its rows (by their numbers).</p></details></div>
      <div class="card"><${H} style="margin-top:0">Versions</${H}><p class="small muted">Every save is kept. Compare a version with the scenario as it is now, or put it back (the scenario as it is now is kept too).</p>
        ${v.versions.length ? table([{ label: "Saved", value: (x) => x.saved || "" }, { label: "By", value: (x) => x.by || "" },
          { label: "What", value: (x) => x.note || "" }, { label: "Steps", value: (x) => x.steps },
          { label: "", html: (x) => `<button class="btn sm" data-cmp="${esc(x.id)}">Compare with now</button>${x.id !== v.versions[0].id ? ` <button data-perm="asb.scenario" class="btn sm" data-restore="${esc(x.id)}">Put this version back</button>` : ' <span class="small muted">the latest save</span>'}` }],
          v.versions, { sort: false }) : '<div class="empty">No versions kept yet: the next save keeps the first.</div>'}
        <div data-cmpout></div></div>`;
    const saveLinks = async (kind, list) => {
      try { await api(`${API}/scenarios/${enc(name)}/links`, { method: "PUT", body: { [kind]: list } }); toast("Saved", "ok"); renderHistory(box); }
      catch (e) { toast(errorText(e), "bad"); }
    };
    $("[data-savetake]", box).addEventListener("click", async () => {
      const pool = $("[data-pool]", box).value.trim();
      try {
        await api(`${API}/scenarios/${enc(name)}/links`, { method: "PUT", body: { data_reservation: { take: $("[data-take]", box).value, ...(pool ? { pool } : {}) } } });
        toast("Saved", "ok");
      } catch (e) { toast(errorText(e), "bad"); }
    });
    $("[data-indep]", box).addEventListener("change", async (e) => {
      try { await api(`${API}/scenarios/${enc(name)}/links`, { method: "PUT", body: { independent: e.target.checked } }); toast("Saved", "ok"); }
      catch (err) { toast(errorText(err), "bad"); e.target.checked = !e.target.checked; }
    });
    $$("[data-link]", box).forEach((b) => b.addEventListener("click", () => {
      const kind = b.dataset.link, id = $(`[data-lid="${kind}"]`, box).value.trim();
      if (!id) { toast("Give its id", "bad"); return; }
      saveLinks(kind, [...(cur[kind] || []), { id, url: $(`[data-lurl="${kind}"]`, box).value.trim(), title: $(`[data-ltitle="${kind}"]`, box).value.trim() }]);
    }));
    $$("[data-unlink]", box).forEach((b) => b.addEventListener("click", () => {
      const kind = b.dataset.unlink;
      saveLinks(kind, (cur[kind] || []).filter((_, i) => i !== +b.dataset.i));
    }));
    $$("[data-cmp]", box).forEach((b) => b.addEventListener("click", async () => {
      const out = $("[data-cmpout]", box);
      try {
        const c = await api(`${API}/scenarios/${enc(name)}/versions/compare?from=${enc(b.dataset.cmp)}&to=current`);
        out.innerHTML = c.same ? '<p class="small">The same as now.</p>' : `<${H}>From that version to now</${H}><ul class="small">${c.changes.map((x) =>
          `<li>${x.step ? `Step <b>${esc(x.step)}</b> ${esc(x.change)}` : `${esc(x.change)}:`} ${esc(x.what)}</li>`).join("")}</ul>`;
      } catch (e) { out.innerHTML = `<p class="small">${esc(errorText(e))}</p>`; }
    }));
    $$("[data-restore]", box).forEach((b) => b.addEventListener("click", async () => {
      if (st.dirty && !(await confirmDialog("The scenario has unsaved changes: putting a version back drops them. Go on?"))) return;
      if (!st.dirty && !(await confirmDialog("Put this version back? The scenario as it is now stays in the versions."))) return;
      try {
        await api(`${API}/scenarios/${enc(name)}/versions/${enc(b.dataset.restore)}/restore`, { method: "POST" });
        st.dirty = false; toast("That version is back", "ok"); editor(page, ctx, name, "history");
      } catch (e) { toast(errorText(e), "bad"); }
    }));
  }

  // ---------------- the steps a persona does by hand (set by the project's administrators) ----------------
  async function renderManual(box, chosen) {
    box.innerHTML = '<div class="card" style="margin-top:12px"><span class="spin"></span></div>';
    let m;
    try { m = await api(`${API}/scenarios/${enc(name)}/manual`); }
    catch (e) { box.innerHTML = `<div class="card" style="margin-top:12px"><div class="empty">${esc(errorText(e))}</div></div>`; return; }
    if (!m.personas.length) {
      box.innerHTML = `<div class="card" style="margin-top:12px"><${H} style="margin-top:0">Done by hand</${H}>
        <p class="small">This project has no personas yet. Make them in Project settings › Personas, then choose here the steps each does by hand.</p></div>`;
      return;
    }
    const pid = chosen && m.personas.some((p) => p.id === chosen) ? chosen : m.personas[0].id;
    const set = (m.manual || {})[pid] || { steps: [], values: [] };
    const values = set.values.length ? set.values.map((v) => ({ ...v })) : [];
    let ticked = [...set.steps];
    // what each step gives the later steps (the Values between steps tab's data): the values it produces, then its
    // own data columns; a step done by hand gives only the values asked for on Continue
    if (!st.flow) await E.loadFlow();
    const flow = st.flow;
    const cols = (id) => { const s = flow && flow.steps.find((x) => x["Step ID"] === id); return s ? E.columnsOf(flow, s) : { gives: [], own: [] }; };
    // each {{step.Column}} a step reads: the step it comes from, the column, the step that reads it
    const reads = flow ? flow.needs.flatMap((n) => [...String(n.Now || "").matchAll(/\{\{\s*([^.{}]+?)\.([^{}]+?)\s*\}\}/g)]
      .map((r) => ({ from: r[1], col: r[2], by: n["Step ID"] }))) : [];
    // asked by default for these steps: what they produce, and their data columns a step after them reads
    const defaults = (ids) => [...new Set(ids.flatMap((id) => [...cols(id).gives,
      ...cols(id).own.filter((c) => reads.some((r) => r.from === id && r.col === c && !ids.includes(r.by)))]))];
    const offered = (ids) => [...new Set(ids.flatMap((id) => [...cols(id).gives, ...cols(id).own]))];
    const stepOf = (id) => m.steps.find((s) => s.id === id) || { id };
    const same = (a, b) => a.toLowerCase() === b.toLowerCase();
    const pickList = () => {
      const opt = (c) => values.some((v) => same(v.name, c)) ? "" : `<option value="${esc(c)}">${esc(c)}</option>`;
      const groups = ticked.flatMap((id) => {
        const { gives, own } = cols(id), label = `${stepOf(id).title || id} (${id})`;
        return [[`${label}: produces`, gives], [`${label}: its data`, own]];
      }).map(([label, list]) => [label, list.map(opt).join("")]).filter(([, o]) => o);
      return groups.length ? `<select data-mvpick aria-label="Value to ask for"><option value="">Choose a column…</option>${groups.map(([l, o]) => `<optgroup label="${esc(l)}">${o}</optgroup>`).join("")}</select>` : "";
    };
    const draw = () => {
      const known = offered(ticked);
      const picker = flow && ticked.length ? pickList() : "";
      box.innerHTML = `<div class="card" style="margin-top:12px"><${H} style="margin-top:0">Done by hand</${H}>
        <p class="small">When a member with this persona runs the scenario, the run stops before these steps; they do them in the real system and press Continue,
          giving the values the steps produced; the run then goes on with the next step. The run waits at most ${esc(m.wait_minutes)} minutes (Platform settings › Automation Scenario Builder), then stops.
          Other people run every step as usual.</p>
        <div class="toolbar"><label>Persona<select data-mpersona>${m.personas.map((p) => `<option value="${esc(p.id)}" ${p.id === pid ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
          <span class="small muted">${esc((m.personas.find((p) => p.id === pid) || {}).apps?.join(", ") || "")}</span></div>
        <p class="small"><b>Steps done by hand</b> <span class="muted">(steps next to each other)</span></p>
        ${table([{ label: "", html: (s) => s.framework ? `<input type="checkbox" data-mstep="${esc(s.id)}" ${ticked.includes(s.id) ? "checked" : ""} aria-label="Step ${esc(s.id)} done by hand">` : "" },
                 { label: "Step", html: (s, i) => `${esc(s.title || s.id)} <span class="small muted">${esc(s.id)}</span>` },
                 { label: "Application", value: (s) => s.application || "—" }], m.steps, { empty: "The scenario has no steps yet." })}
        <p class="small" style="margin-top:12px"><b>Values asked for on Continue</b> <span class="muted">(what the steps done by hand give the later steps.
          Ticking a step adds what it produces and its data that later steps use, each required: remove what is not needed)</span></p>
        ${!flow ? `<div class="note warn small">The steps' columns could not be read${st.flowError ? `: ${esc(st.flowError)}` : ""}. Type the value names.</div>` : ""}
        <div data-mvalues>${values.map((v, i) => `<div class="toolbar">${flow ? `<span class="mvname" data-mvname="${i}">${esc(v.name)}</span>`
            : `<input data-mvname="${i}" value="${esc(v.name)}" placeholder="Value name" aria-label="Value name" size="28">`}
          <label class="check small"><input type="checkbox" data-mvreq="${i}" ${v.required ? "checked" : ""}> required</label>
          <button class="btn sm" data-mvdel="${i}" aria-label="Remove ${esc(v.name)}">✕</button>
          ${flow && v.name && !known.some((c) => same(c, v.name)) ? '<span class="small handnote">not a column of the steps done by hand</span>' : ""}</div>`).join("")
          || '<p class="small muted">None asked.</p>'}</div>
        <div class="toolbar">${!flow ? '<button class="btn sm" data-mvadd>Add a value</button>'
          : !ticked.length ? '<span class="small muted">Tick the steps done by hand to choose their values.</span>'
          : picker ? `<button class="btn sm" data-mvadd>Add a value</button><span data-mvpickbox hidden>${picker}</span>`
          : '<span class="small muted">Every column of these steps is asked.</span>'}</div>
        <div class="toolbar" style="margin-top:12px"><button data-perm="project.manage" class="btn primary" data-msave>Save</button>
          ${set.steps.length ? '<button data-perm="project.manage" class="btn" data-mclear>None by hand</button>' : ""}</div></div>`;
      const keep = () => $$("[data-mvreq]", box).forEach((c) => {
        const i = +c.dataset.mvreq, input = $(`input[data-mvname="${i}"]`, box);
        values[i] = { name: input ? input.value.trim() : values[i].name, required: c.checked };
      });
      $("[data-mpersona]", box).addEventListener("change", (e) => renderManual(box, e.target.value));
      // ticking a step adds its defaults; unticking takes away the defaults only it gave
      $$("[data-mstep]", box).forEach((c) => c.addEventListener("change", () => {
        keep();
        const before = ticked;
        ticked = $$("[data-mstep]:checked", box).map((x) => x.dataset.mstep);
        const now = offered(ticked);
        const gone = defaults(before.filter((id) => !ticked.includes(id))).filter((x) => !now.includes(x));
        for (let i = values.length - 1; i >= 0; i--) if (gone.includes(values[i].name)) values.splice(i, 1);
        defaults(ticked.filter((id) => !before.includes(id))).forEach((x) => {
          if (!values.some((v) => same(v.name, x))) values.push({ name: x, required: true });
        });
        draw();
      }));
      const add = $("[data-mvadd]", box);
      if (add) add.addEventListener("click", () => {
        keep();
        const pickBox = $("[data-mvpickbox]", box);
        if (!pickBox) { values.push({ name: "", required: true }); draw(); return; }
        add.hidden = true; pickBox.hidden = false; $("[data-mvpick]", box).focus();
      });
      const pick = $("[data-mvpick]", box);
      if (pick) pick.addEventListener("change", () => { if (!pick.value) return; keep(); values.push({ name: pick.value, required: true }); draw(); });
      $$("[data-mvdel]", box).forEach((b) => b.addEventListener("click", () => { keep(); values.splice(+b.dataset.mvdel, 1); draw(); }));
      const put = async (body, done) => {
        try { await api(`${API}/scenarios/${enc(name)}/manual/${enc(pid)}`, { method: "PUT", body }); toast(done, "ok"); renderManual(box, pid); }
        catch (e) { toast(errorText(e), "bad"); }
      };
      $("[data-msave]", box).addEventListener("click", () => {
        keep();
        put({ steps: ticked, values: values.filter((v) => v.name) }, "Saved");
      });
      const clear = $("[data-mclear]", box);
      if (clear) clear.addEventListener("click", () => put({ steps: [], values: [] }, "No step is done by hand for this persona"));
    };
    draw();
  }

  function savedFirst(box, what) {
    if (!st.dirty) return false;
    box.innerHTML = `<div class="card"><div class="note warn">The scenario has unsaved changes. ${esc(what)} uses the saved scenario: save it first.
      <button data-perm="asb.scenario" class="btn sm primary" data-save2>Save</button></div></div>`;
    $("[data-save2]", box).addEventListener("click", async () => { if (await save()) renderBody(); });
    return true;
  }

  function renderBody() {
    const body = $("[data-body]", page);
    $("[data-dupcard]", page).style.display = st.tab === "steps" ? "" : "none";
    $("[data-valcard]", page).style.display = st.tab === "steps" || st.tab === "run" ? "" : "none";
    if (st.tab === "flow") return renderFlow(body);
    if (st.tab === "plan") { if (!savedFirst(body, "The plan preview")) E.renderPlan(body); return; }
    if (st.tab === "data") { if (!savedFirst(body, "Test data")) renderData(body); return; }
    if (st.tab === "run") { if (!savedFirst(body, "Run")) renderRun(body); return; }
    if (st.tab === "history") return renderHistory(body);
    if (st.tab === "manual") { if (!savedFirst(body, "Done by hand")) renderManual(body); return; }
    if (st.mode === "list") {
      body.innerHTML = `<div class="grid g12 scgrid e2e" style="margin-top:12px">
        <div class="card scpicker"><${H} style="margin-top:0">Tests</${H}>
          <div class="toolbar"><select data-p="fw" aria-label="Framework"><option value="">All frameworks</option>${E.lib.frameworks.map((f) => `<option>${esc(f)}</option>`).join("")}</select>
            <button class="btn sm" data-refresh title="Read the frameworks again">⟳</button></div>
          <input type="search" data-p="q" placeholder="Search: name, data it uses, file…" aria-label="Search" style="width:100%;margin-top:8px">
          <div class="small muted" style="margin:6px 0" data-pickhelp></div>
          <div data-pick></div>
          <${H}>Other steps</${H}><div class="small muted">Steps with no framework: a wait, a person's confirmation, an API call, a database query.</div><div data-kindpalette></div></div>
        <div class="card"><${H} style="margin-top:0">Steps</${H}><div data-steps></div></div></div>`;
      for (const k of ["fw", "q"]) $(`[data-p="${k}"]`, body).value = st.pick[k];
      $$("select[data-p]", body).forEach((s) => s.addEventListener("change", () => { st.pick[s.dataset.p] = s.value; renderPicker(); }));
      $('[data-p="q"]', body).addEventListener("input", (e) => { st.pick.q = e.target.value; renderPicker(); });
      $("[data-refresh]", body).addEventListener("click", async () => {
        try { E.lib = await api(`${API}/library?refresh=1`); byId.clear(); E.lib.items.forEach((k) => byId.set(k.id, k)); renderPicker(); toast(`${E.lib.items.filter((k) => k.type === "Test").length} tests`, "ok"); }
        catch (e) { toast(errorText(e), "bad"); }
      });
      renderPicker();
      E.renderKindPalette($("[data-kindpalette]", body));
    } else {
      body.innerHTML = `<div class="card guided" style="margin-top:12px">
          <${H} style="margin-top:0"><span class="stepno">1</span> Which frameworks does the scenario use?</${H}>
          <div class="chips">${E.lib.frameworks.map((f) => `<button class="chip toggle ${st.guided.has(f) ? "on" : ""}" data-gfw="${esc(f)}" aria-pressed="${st.guided.has(f)}">${esc(f)}</button>`).join("")}</div>
          <p class="small muted">Choose one or more: their tests are shown below.</p></div>
        <div class="grid g2 scgrid e2e">
          <div class="card guided"><${H} style="margin-top:0"><span class="stepno">2</span> Drag the tests you need</${H}>
            <input type="search" data-gq placeholder="Find…" aria-label="Find" style="width:100%"><div data-palette></div></div>
          <div class="card guided scfollow"><${H} style="margin-top:0"><span class="stepno">3</span> Your scenario</${H}>
            <div data-steps></div>
            <p class="small muted">Drag a step to change the order. Then give the steps their values: <a href="${home}/${enc(name)}/flow" data-goflow>${FLOW}</a>.</p></div></div>`;
      $$("[data-gfw]", body).forEach((b) => b.addEventListener("click", () => { const f = b.dataset.gfw; st.guided.has(f) ? st.guided.delete(f) : st.guided.add(f); renderBody(); }));
      $("[data-gq]", body).value = st.pick.gq;
      $("[data-gq]", body).addEventListener("input", (e) => { st.pick.gq = e.target.value; renderPalette(); });
      $("[data-goflow]", body).addEventListener("click", (e) => { e.preventDefault(); st.tab = "flow"; renderTabs(); renderBody(); });
      renderPalette();
    }
    renderSteps();
  }

  Object.assign(E, { renderTabs, renderHistory, renderManual, savedFirst, renderBody });
}
