// Access tokens (GAP-16): the person's menu › Access tokens. A token lets a CI pipeline start runs and read their
// results without anyone's password: made for one project, with permissions chosen from one's own there, shown
// once, with an expiry; revoked here.

import { api, esc, when, toast, dialog, errorText, $, $$ } from "../ui.js";

export async function tokensScreen() {
  const d = dialog(`<h2 style="margin-top:0">Access tokens</h2>
    <p class="small">For a CI pipeline: it starts runs and reads their results with a token instead of a password.
      A token gets only permissions you hold, in one project, and stops working when it expires or you revoke it.</p>
    <div data-fresh></div><div data-list></div>
    <h3>New token</h3><div data-form></div><div class="note bad" data-msg role="alert" hidden></div>
    <div class="toolbar" style="margin-top:10px"><button class="btn" data-close>Close</button></div>`, { wide: true });
  const list = $("[data-list]", d.el), form = $("[data-form]", d.el), fresh = $("[data-fresh]", d.el);
  const msg = $("[data-msg]", d.el);
  const fail = (e) => { msg.hidden = false; msg.textContent = errorText(e); };
  let data;
  async function load() {
    try { data = await api("/api/access-tokens"); } catch (e) { fail(e); return; }
    list.innerHTML = data.tokens.length ? `<table class="table"><thead><tr><th>Name</th><th>Project</th><th>May</th>
        <th>Expires</th><th>Last used</th><th>State</th><th></th></tr></thead><tbody>${data.tokens.map((t) => `<tr>
        <td>${esc(t.name)}</td><td>${esc(t.project)}</td><td class="small">${t.permissions.map(esc).join(", ")}${(t.can_add || []).length
          ? `<div class="note warn small" style="margin-top:4px">Made before VALIQE could give it: ${t.can_add.map((c) => esc(c.label)).join(", ")}.
             <button class="btn sm" data-add="${esc(t.id)}">Add to this token</button></div>` : ""}</td>
        <td>${when(t.expires_at)}</td><td>${t.last_used ? when(t.last_used) : "never"}</td><td>${esc(t.state)}</td>
        <td>${t.state === "active" ? `<button class="btn sm" data-revoke="${esc(t.id)}">Revoke</button>` : ""}</td></tr>`).join("")}
        </tbody></table>` : `<p class="small muted">You have no access tokens.</p>`;
    // GAP-42: a permission VALIQE gained after the token was made, which you hold: added to the same token
    $$("[data-add]", list).forEach((b) => b.addEventListener("click", async () => {
      const t = data.tokens.find((x) => x.id === b.dataset.add);
      try {
        await api(`/api/access-tokens/${encodeURIComponent(t.id)}/permissions`, { method: "POST", body: { permissions: t.can_add.map((c) => c.id) } });
        toast("Added to the token: it keeps working as before", "ok"); load();
      } catch (e) { fail(e); }
    }));
    $$("[data-revoke]", list).forEach((b) => b.addEventListener("click", async () => {
      try { await api(`/api/access-tokens/${encodeURIComponent(b.dataset.revoke)}/revoke`, { method: "POST", body: {} }); toast("Token revoked", "ok"); load(); }
      catch (e) { fail(e); }
    }));
    drawForm();
  }
  function drawForm() {
    const projects = data.projects || [];
    if (!projects.length) { form.innerHTML = `<p class="small muted">You are not a member of any project yet.</p>`; return; }
    form.innerHTML = `<label>Name <input data-name maxlength="80" placeholder="which pipeline uses it"></label>
      <label>Project <select data-project>${projects.map((p) => `<option value="${esc(p.id)}">${esc(p.id)}</option>`).join("")}</select></label>
      <label>Expires after <input data-days type="number" min="1" max="365" value="90"> days</label>
      <div data-perms class="small" style="margin:6px 0"></div>
      <button class="btn primary" data-make>Make token</button>`;
    const perms = () => {
      const p = projects.find((x) => x.id === $("[data-project]", form).value) || projects[0];
      $("[data-perms]", form).innerHTML = p.permissions.map((x) => `<label style="display:inline-block;margin-right:10px">
        <input type="checkbox" value="${esc(x)}" ${["exec.run", "exec.view"].includes(x) ? "checked" : ""}> ${esc(x)}</label>`).join("");
    };
    perms();
    $("[data-project]", form).addEventListener("change", perms);
    $("[data-make]", form).addEventListener("click", async () => {
      msg.hidden = true;
      const body = { name: $("[data-name]", form).value.trim(), project: $("[data-project]", form).value,
        days: Number($("[data-days]", form).value), permissions: $$("[data-perms] input:checked", form).map((i) => i.value) };
      try {
        const out = await api("/api/access-tokens", { method: "POST", body });
        fresh.innerHTML = `<div class="note ok">Copy the token now: it is not shown again.
          <pre class="small" style="user-select:all">${esc(out.token)}</pre></div>`;
        load();
      } catch (e) { fail(e); }
    });
  }
  load();
}
