// Administration › Roles: what each role allows, as a grid of the permissions (grouped by menu) against the roles.
// Ready-made roles are fixed; copy one to make a custom role, whose tick boxes can be changed.

import { api, esc, toast, dialog, confirmDialog, errorText, $, $$ } from "../ui.js";

const enc = encodeURIComponent;

// opts.areas: the permission areas shown (the standalone builder: its own, "asb"); none: every one.
export async function rolesAdmin(page, opts = {}) {
  page.innerHTML = `<h1>Roles</h1><p class="sub">What each role allows in a project</p><span class="spin"></span>`;
  let d;
  try { d = await api("/api/roles"); }
  catch (e) { page.innerHTML = `<h1>Roles</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  render(d);

  function render(data) {
    d = data;
    const changed = new Map();          // role id -> Set of permissions (custom roles being edited)
    const perms = (r) => changed.get(r.id) || new Set(r.permissions);
    const areas = d.areas.filter((a) => !opts.areas || opts.areas.includes(a.id))
      .map((a) => ({ ...a, perms: d.permissions.filter((p) => p.area === a.id) }));
    page.innerHTML = `<h1>Roles</h1>
      <p class="sub">A person holds one role in each of their projects (Administration › Users or Projects › Members).
        Platform administrators may do everything, everywhere, whatever their role.</p>
      <div class="card" style="overflow-x:auto"><table class="rolegrid">
        <thead><tr><th>Permission</th>${d.roles.map((r) => `<th class="c" title="${esc(r.description || "")}">
          ${r.builtin ? esc(r.name) : `<a href="#" data-edit="${esc(r.id)}">${esc(r.name)}</a>`}
          <div class="small muted">${r.builtin ? "ready-made" : "custom"} · ${r.members} member${r.members === 1 ? "" : "s"}</div></th>`).join("")}</tr></thead>
        <tbody>${areas.map((a) => `<tr class="area"><th colspan="${d.roles.length + 1}">${esc(a.name)}</th></tr>
          ${a.perms.map((p) => `<tr><td>${esc(p.label)}<div class="small muted mono">${esc(p.id)}</div></td>
            ${d.roles.map((r) => `<td class="c"><input type="checkbox" data-role="${esc(r.id)}" data-perm-id="${esc(p.id)}"
              aria-label="${esc(r.name)}: ${esc(p.label)}" ${r.permissions.includes(p.id) ? "checked" : ""} ${r.builtin ? "disabled" : ""}></td>`).join("")}</tr>`).join("")}`).join("")}
        </tbody></table>
        <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-save disabled>Save changes</button>
          <button class="btn" data-discard disabled>Discard</button><span class="small muted" data-state role="status" aria-live="polite"></span></div></div>
      <div class="card"><h2>New role</h2>
        <div class="toolbar" style="flex-wrap:wrap"><label>Name<input data-name size="22" autocomplete="off"></label>
          <label>Description<input data-desc size="40" autocomplete="off"></label>
          <label>Start from<select data-from><option value="">nothing ticked</option>${d.roles.map((r) => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join("")}</select></label>
          <button class="btn primary" data-create>Create</button></div>
        <p class="small muted">Example: “Scenario author” from Viewer, with Create, edit, copy and delete scenarios and Run and stop scenarios ticked.</p></div>`;

    const refresh = () => {
      const n = [...changed.entries()].filter(([id, set]) => {
        const r = d.roles.find((x) => x.id === id);
        return set.size !== r.permissions.length || r.permissions.some((p) => !set.has(p));
      }).length;
      $("[data-save]", page).disabled = $("[data-discard]", page).disabled = !n;
      $("[data-state]", page).textContent = n ? `${n} role(s) changed` : "";
    };
    $$("input[data-role]", page).forEach((c) => c.addEventListener("change", () => {
      const r = d.roles.find((x) => x.id === c.dataset.role);
      const set = new Set(perms(r));
      if (c.checked) set.add(c.dataset.permId); else set.delete(c.dataset.permId);
      changed.set(r.id, set);
      refresh();
    }));
    $("[data-discard]", page).addEventListener("click", () => render(d));
    $("[data-save]", page).addEventListener("click", async () => {
      try {
        let last = d;
        for (const [id, set] of changed) {
          last = await api(`/api/roles/${enc(id)}`, { method: "PUT", body: { permissions: [...set] } });
        }
        toast("Roles saved: they apply at once", "ok");
        render(last);
      } catch (e) { toast(errorText(e), "bad"); }
    });
    $("[data-create]", page).addEventListener("click", async () => {
      const body = { name: $("[data-name]", page).value.trim(), description: $("[data-desc]", page).value.trim() };
      if ($("[data-from]", page).value) body.copy_of = $("[data-from]", page).value; else body.permissions = [];
      try { render(await api("/api/roles", { method: "POST", body })); toast("Role created: tick what it allows", "ok"); }
      catch (e) { toast(errorText(e), "bad"); }
    });
    $$("[data-edit]", page).forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault();
      const r = d.roles.find((x) => x.id === a.dataset.edit);
      const dlg = dialog(`<h2>${esc(r.name)}</h2>
        <label style="display:block;margin-bottom:8px">Name<input data-n value="${esc(r.name)}" style="width:100%"></label>
        <label style="display:block;margin-bottom:12px">Description<input data-dsc value="${esc(r.description || "")}" style="width:100%"></label>
        <div class="toolbar"><button class="btn primary" data-ok>Save</button>
          <button class="btn danger" data-del ${r.members ? `disabled title="${r.members} member(s) hold it: give them another role first"` : ""}>Delete</button>
          <button class="btn" data-close>Cancel</button></div>`);
      $("[data-ok]", dlg.el).addEventListener("click", async () => {
        try {
          render(await api(`/api/roles/${enc(r.id)}`, { method: "PUT", body: { name: $("[data-n]", dlg.el).value.trim(), description: $("[data-dsc]", dlg.el).value.trim() } }));
          dlg.close(); toast("Role saved", "ok");
        } catch (e) { toast(errorText(e), "bad"); }
      });
      $("[data-del]", dlg.el).addEventListener("click", async () => {
        dlg.close();
        if (!(await confirmDialog(`Delete the role ${r.name}?`, "Delete", { danger: true }))) return;
        try { render(await api(`/api/roles/${enc(r.id)}/delete`, { method: "POST", body: {} })); toast("Role deleted", "ok"); }
        catch (e) { toast(errorText(e), "bad"); }
      });
    }));
  }
}
