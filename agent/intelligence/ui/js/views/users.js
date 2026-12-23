// Sign-in (4.7.8): the sign-in screen, the person's menu in the header (project, password, sign out),
// choosing a new password, and Administration › Users.

import { api, esc, when, table, toast, dialog, confirmDialog, errorText, access, storage, $, $$ } from "../ui.js";
import { noticeSwitch } from "../jobnotice.js";
import { tokensScreen } from "./tokens.js";

const enc = encodeURIComponent;

// Sign-in off: the project to work in is this browser's choice ("All projects": everything, as before).
// Sign-in off: the person's switch for job end notices (FEA-11), kept in this browser.
export function localNoticeSwitch(slot) {
  if (!slot) return;
  const b = document.createElement("button");
  b.type = "button";
  b.className = "btn sm ghost";
  b.dataset.jobnotice = "";
  slot.appendChild(b);
  noticeSwitch(b);
}

export function localProjects(slot, projects, current) {
  if (!slot || projects.length < 2) return;
  slot.innerHTML = `<select id="projectSelect" aria-label="Project" title="Project (sign-in is off: any project may be opened)">
    <option value="">All projects</option>${projects.map((p) =>
      `<option value="${esc(p.id)}" ${p.id === current ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>`;
  $("#projectSelect", slot).addEventListener("change", (e) => {
    storage("qeip.project", e.target.value);
    location.hash = "#/";
    location.reload();
  });
}

export function signInScreen(message = "", title = "BayOne VALIQE") {
  document.body.classList.add("signin");
  const box = document.createElement("div");
  box.className = "backdrop";
  box.style.background = "var(--bg)";
  box.innerHTML = `<form class="dialog" style="max-width:360px" data-signin>
      <h2 style="margin-top:0">${esc(title)}</h2><p class="small muted">Sign in to continue.</p>
      ${message ? `<div class="note bad">${esc(message)}</div>` : ""}
      <label style="display:block;margin-bottom:8px">Name<input data-n autocomplete="username" style="width:100%" required></label>
      <label style="display:block;margin-bottom:12px">Password<input data-pw type="password" autocomplete="current-password" style="width:100%" required></label>
      <label data-code-row hidden style="display:block;margin-bottom:12px">Code from your authenticator app (or a recovery code)<input data-code autocomplete="one-time-code" inputmode="numeric" style="width:100%"></label>
      <button class="btn primary" type="submit" style="width:100%">Sign in</button>
      <div data-more class="small" style="margin-top:10px"></div></form>`;
  document.body.appendChild(box);
  $("[data-n]", box).focus();
  api("/api/session").then((s) => {           // what else the platform offers: a reset link (GAP-25)
    const o = s.options || {};
    const more = $("[data-more]", box);
    if (o.company_code) {                        // back from the company sign-in: VALIQE's two-step code next
      box.dataset.company = "1";
      $$("[data-n], [data-pw]", box).forEach((i) => { i.required = false; i.closest("label").hidden = true; });
      $("[data-code-row]", box).hidden = false;
      $("[data-code-row]", box).dataset.asked = "1";
      $("[data-code]", box).focus();
      return;
    }
    if (o.password === false) {                  // only the company sign-in works (DEP-01)
      $$("[data-n], [data-pw]", box).forEach((i) => { i.required = false; i.closest("label").hidden = true; });
      $("[data-signin] button[type=submit]", box).hidden = true;
    }
    if (o.company) more.insertAdjacentHTML("beforeend", `<a class="btn" href="/api/oidc/start" style="width:100%;margin-bottom:10px;text-align:center">Sign in with ${esc(o.company_label)}</a><br>`);
    if (o.reset) more.insertAdjacentHTML("beforeend", `<a href="#" data-forgot>Forgot your password?</a>`);
    const forgot = $("[data-forgot]", box);
    if (forgot) forgot.addEventListener("click", (e) => { e.preventDefault(); forgotDialog($("[data-n]", box).value.trim()); });
  }).catch(() => {});
  $("[data-signin]", box).addEventListener("submit", async (e) => {
    e.preventDefault();
    const codeRow = $("[data-code-row]", box);
    try {
      if (box.dataset.company === "1") {
        await api("/api/oidc/code", { method: "POST", body: { code: $("[data-code]", box).value.trim() } });
        location.reload();
        return;
      }
      const name = $("[data-n]", box).value.trim();
      const body = { name, password: $("[data-pw]", box).value };
      if (!codeRow.hidden) body.code = $("[data-code]", box).value.trim();
      await api("/api/login", { method: "POST", body });
      forgetOthers(name);
      location.reload();
    } catch (err) {
      if (err.detail && err.detail.mfa === "code") {       // two-step sign-in (GAP-25): the app's code next
        codeRow.hidden = false;
        $("[data-code]", box).value = "";
        $("[data-code]", box).focus();
        if (codeRow.dataset.asked === "1") toast(err.message, "bad");     // a wrong code, not the first ask
        codeRow.dataset.asked = "1";
        return;
      }
      box.remove();
      signInScreen(errorText(err), title);
    }
  });
}

// Two-step sign-in (GAP-25): set up an authenticator app, recovery codes, turn it off. forced: required and not
// set up yet: nothing else opens until it is.
export async function mfaScreen(user, forced = false) {
  let st;
  try { st = await api("/api/account/mfa"); } catch (e) { toast(errorText(e), "bad"); return; }
  const codesHtml = (codes) => `<p class="small">Recovery codes: each works once, instead of the app's code. Keep them somewhere safe; they are not shown again.</p>
    <pre class="small" style="user-select:all">${codes.map(esc).join("\n")}</pre>`;
  const d = dialog(`<h2 style="margin-top:0">Two-step sign-in</h2>
    ${forced ? `<p class="small">${esc(user.name)}, two-step sign-in is required for you: set up an authenticator app to continue.</p>` : ""}
    <div data-body></div><div class="note bad" data-msg role="alert" hidden></div>
    <div class="toolbar" style="margin-top:10px">${forced ? `<button class="btn" data-out>Sign out</button>` : `<button class="btn" data-close>Close</button>`}</div>`);
  if (forced) {
    d.el.closest(".backdrop").style.background = "var(--bg)";
    $("[data-out]", d.el).addEventListener("click", signOut);
  }
  const body = $("[data-body]", d.el), msg = $("[data-msg]", d.el);
  const fail = (e) => { msg.hidden = false; msg.textContent = errorText(e); };
  const done = (codes) => {
    body.innerHTML = `<div class="note ok">Two-step sign-in is on: a sign-in asks for the app's code after your password.</div>${codesHtml(codes)}
      ${forced ? `<button class="btn primary" data-go>Continue</button>` : ""}`;
    if (forced) $("[data-go]", body).addEventListener("click", () => location.reload());
  };
  if (!st.enabled) {
    body.innerHTML = `<p class="small">An authenticator app on your phone makes a new six-digit code every 30 seconds.</p>
      <button class="btn primary" data-setup>Set up an app</button>`;
    $("[data-setup]", body).addEventListener("click", async () => {
      try {
        const s = await api("/api/account/mfa/setup", { method: "POST", body: {} });
        body.innerHTML = `<p class="small">In the app, add an account with this key (or open the link on the phone):</p>
          <pre class="small" style="user-select:all">${esc(s.secret)}</pre><p class="small"><a href="${esc(s.uri)}">Open in the authenticator app</a></p>
          <label style="display:block">The code the app shows now<input data-c inputmode="numeric" autocomplete="one-time-code" style="width:100%"></label>
          <button class="btn primary" data-confirm style="margin-top:8px">Turn on</button>`;
        $("[data-confirm]", body).addEventListener("click", async () => {
          try { done((await api("/api/account/mfa/enable", { method: "POST", body: { code: $("[data-c]", body).value.trim() } })).recovery_codes); msg.hidden = true; }
          catch (e) { fail(e); }
        });
      } catch (e) { fail(e); }
    });
    return;
  }
  body.innerHTML = `<div class="note ok">Two-step sign-in is on. Recovery codes left: ${st.recovery_left}.</div>
    <label style="display:block">The app's current code<input data-c inputmode="numeric" style="width:100%"></label>
    <button class="btn" data-new style="margin-top:6px">New recovery codes</button>
    ${st.required ? '<p class="small muted">It is required for you, so it cannot be turned off.</p>' : `
    <label style="display:block;margin-top:10px">Your password<input data-p type="password" autocomplete="current-password" style="width:100%"></label>
    <button class="btn" data-off style="margin-top:6px">Turn off</button>`}`;
  $("[data-new]", body).addEventListener("click", async () => {
    try { done((await api("/api/account/mfa/recovery", { method: "POST", body: { code: $("[data-c]", body).value.trim() } })).recovery_codes); msg.hidden = true; }
    catch (e) { fail(e); }
  });
  const off = $("[data-off]", body);
  if (off) off.addEventListener("click", async () => {
    try { await api("/api/account/mfa/disable", { method: "POST", body: { password: $("[data-p]", body).value } }); d.close(); toast("Two-step sign-in is off", "ok"); }
    catch (e) { fail(e); }
  });
}

// Self-service password reset (GAP-25): a one-time link to the account's email; the same answer either way.
function forgotDialog(who) {
  const dlg = dialog(`<h2>Forgot your password?</h2>
    <p class="small">Give your name or email. A link to choose a new password goes to the email of your account.</p>
    <label style="display:block">Name or email<input data-who value="${esc(who)}" style="width:100%" autocomplete="username"></label>
    <div class="note" data-said hidden></div>
    <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-ok>Send the link</button><button class="btn" data-close>Close</button></div>`);
  $("[data-ok]", dlg.el).addEventListener("click", async () => {
    const said = $("[data-said]", dlg.el);
    try {
      const r = await api("/api/password-reset", { method: "POST", body: { who: $("[data-who]", dlg.el).value.trim() } });
      said.textContent = r.message;
    } catch (err) { said.textContent = errorText(err); }
    said.hidden = false;
  });
}

export function resetScreen(token) {
  document.body.classList.add("signin");
  const box = document.createElement("div");
  box.className = "backdrop";
  box.style.background = "var(--bg)";
  box.innerHTML = `<form class="dialog" style="max-width:360px" data-reset>
      <h2 style="margin-top:0">Choose a new password</h2>
      <div class="note bad" data-msg role="alert" hidden></div>
      <label style="display:block;margin-bottom:8px">New password<input data-new type="password" autocomplete="new-password" style="width:100%" required></label>
      <label style="display:block;margin-bottom:12px">New password again<input data-again type="password" autocomplete="new-password" style="width:100%" required></label>
      <button class="btn primary" type="submit" style="width:100%">Set the password</button></form>`;
  document.body.appendChild(box);
  const msg = $("[data-msg]", box);
  $("[data-new]", box).focus();
  $("[data-reset]", box).addEventListener("submit", async (e) => {
    e.preventDefault();
    const password = $("[data-new]", box).value;
    if (password !== $("[data-again]", box).value) { msg.hidden = false; msg.textContent = "The new passwords differ."; return; }
    try {
      await api("/api/password-reset/confirm", { method: "POST", body: { token, password } });
      box.remove();
      location.hash = "#/";
      signInScreen("Your password is set: sign in with it.");
    } catch (err) { msg.hidden = false; msg.textContent = errorText(err); }
  });
}

// forced: a new account, or a password an administrator reset: nothing else opens until it is changed.
export function passwordScreen(user, forced = false) {
  const html = `<form data-pwform>
      <h2 style="margin-top:0">${forced ? "Choose your password" : "Change your password"}</h2>
      ${forced ? `<p class="small">${esc(user.name)}, the password you signed in with was given to you. Choose your own to continue.</p>` : ""}
      <div class="note bad" data-msg role="alert" hidden></div>
      <label style="display:block;margin-bottom:8px">${forced ? "Password you signed in with" : "Current password"}<input data-cur type="password" autocomplete="current-password" style="width:100%" required></label>
      <label style="display:block;margin-bottom:8px">New password<input data-new type="password" autocomplete="new-password" style="width:100%" required></label>
      <label style="display:block;margin-bottom:12px">New password again<input data-again type="password" autocomplete="new-password" style="width:100%" required></label>
      <div class="toolbar"><button class="btn primary" type="submit">Change password</button>
        ${forced ? `<button class="btn" type="button" data-out>Sign out</button>` : `<button class="btn" type="button" data-close>Cancel</button>`}</div></form>`;
  const d = dialog(html);
  if (forced) d.el.closest(".backdrop").style.background = "var(--bg)";
  const msg = $("[data-msg]", d.el);
  $("[data-cur]", d.el).focus();
  if (forced) $("[data-out]", d.el).addEventListener("click", signOut);
  $("[data-pwform]", d.el).addEventListener("submit", async (e) => {
    e.preventDefault();
    const password = $("[data-new]", d.el).value;
    if (password !== $("[data-again]", d.el).value) { msg.hidden = false; msg.textContent = "The new passwords differ."; return; }
    try {
      await api("/api/account/password", { method: "POST", body: { current: $("[data-cur]", d.el).value, password } });
      d.close();
      toast("Password changed", "ok");
      if (forced) location.reload();
    } catch (err) { msg.hidden = false; msg.textContent = errorText(err); }
  });
}

export function noProject(page, user) {
  page.innerHTML = `<h1>No project yet</h1><div class="note">${esc(user.name)}, you are not a member of any project.
    A platform administrator or a project administrator adds people to projects.</div>`;
}

// What this browser kept for the person (filters, chosen application, unsent scenario drafts with their data
// values): forgotten at sign-out, and at a sign-in by someone else, so the next person on a shared machine
// starts clean.
const KEPT = /^(qeip\.|e2e\.)/;
const KEEP_ALWAYS = new Set(["qeip.theme"]);
function forgetKept() {
  try {
    for (const key of Object.keys(localStorage)) if (KEPT.test(key) && !KEEP_ALWAYS.has(key)) localStorage.removeItem(key);
  } catch { /* storage blocked: nothing kept */ }
}
function forgetOthers(name) {
  try {
    if (localStorage.getItem("qeip.user") !== name) forgetKept();
    localStorage.setItem("qeip.user", name);
  } catch { /* storage blocked */ }
}

// USR-C: end every sign-in of a person (their own, or an administrator's for someone else). Asks first; Cancel changes
// nothing. Access tokens are a separate thing and stay: the text says so and, for one's own, opens the tokens screen.
async function signOutEverywhere(who, mine) {
  const ask = mine
    ? "Sign out everywhere? Every browser you are signed in on, including this one, shows the sign-in screen at its next request."
    : `Sign out ${who} everywhere? Every browser they are signed in on shows the sign-in screen at its next request. Their password and account stay as they are.`;
  const tokens = mine
    ? "Access tokens (used by pipelines and the VALIQE local program) are not signed out: revoke them under Access tokens."
    : "Access tokens (used by pipelines and the VALIQE local program) are not signed out: the person revokes theirs under their menu, Access tokens, or disable or archive the account to stop them.";
  const answer = await new Promise((resolve) => {
    const d = dialog(`<p>${esc(ask)}</p><p class="small muted">${esc(tokens)}</p>
      <div class="toolbar"><button class="btn danger" data-ok>Sign out everywhere</button><button class="btn" data-close>Cancel</button>
      ${mine ? `<button class="btn ghost" data-tokens>Access tokens</button>` : ""}</div>`, { onClose: () => resolve("cancel") });
    d.el.querySelector("[data-ok]").addEventListener("click", () => { resolve("ok"); d.close(); });
    const t = d.el.querySelector("[data-tokens]");
    if (t) t.addEventListener("click", () => { resolve("tokens"); d.close(); });
  });
  if (answer === "tokens") { tokensScreen(); return false; }
  if (answer !== "ok") return false;
  await api(mine ? "/api/account/sign-out-everywhere" : `/api/users/${enc(who)}/sign-out`, { method: "POST", body: {} });
  return true;
}

async function signOut() {
  await api("/api/logout", { method: "POST", body: {} });
  forgetKept();
  location.reload();
}

// The header: the project (a choice when the person has more than one), who is signed in, and their menu.
export function userBadge(slot, user) {
  if (!slot) return;
  if (!user) { slot.innerHTML = ""; return; }
  const projects = user.projects || [];
  const role = user.role_name ? ` · ${user.role_name}` : "";
  slot.innerHTML = `${projects.length > 1
      ? `<select id="projectSelect" aria-label="Project" title="Project">${projects.map((p) =>
          `<option value="${esc(p.id)}" ${p.id === user.project ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>`
      : user.project_name ? `<span class="small muted" title="Project">${esc(user.project_name)}</span>` : ""}
    <div style="position:relative">
      <button class="btn sm" data-me aria-haspopup="true" title="Signed in as ${esc(user.name)}${esc(role)}">👤 ${esc(user.display || user.name)} ▾</button>
      <div class="card" data-menu hidden style="position:absolute;right:0;top:32px;z-index:20;padding:6px;min-width:200px">
        <div class="small muted" style="padding:4px 8px">${esc(user.name)}${user.role ? `${esc(role)} in ${esc(user.project_name)}` : ""}${user.platform_admin ? "<br>Platform administrator" : ""}</div>
        <button class="btn ghost" data-pw style="width:100%">Change password</button>
        ${user.mfa_on ? `<button class="btn ghost" data-mfa style="width:100%">Two-step sign-in</button>` : ""}
        ${user.local ? "" : `<button class="btn ghost" data-tokens style="width:100%">Access tokens</button>`}
        <button class="btn ghost" data-jobnotice style="width:100%"></button>
        <button class="btn ghost" data-signout style="width:100%">Sign out</button>
        ${user.local ? "" : `<button class="btn ghost" data-signout-all style="width:100%" title="Ends every sign-in of yours, on every browser">Sign out everywhere</button>`}
      </div></div>`;
  const menu = $("[data-menu]", slot);
  const mfaBtn = $("[data-mfa]", slot);
  if (mfaBtn) mfaBtn.addEventListener("click", () => { menu.hidden = true; mfaScreen(user); });
  $("[data-me]", slot).addEventListener("click", (e) => { e.stopPropagation(); menu.hidden = !menu.hidden; });
  if (slot._closeMenu) document.removeEventListener("click", slot._closeMenu);   // drawn again: one listener, not one more (ARC-63)
  slot._closeMenu = () => { menu.hidden = true; };
  document.addEventListener("click", slot._closeMenu);
  $("[data-pw]", slot).addEventListener("click", () => { menu.hidden = true; passwordScreen(user); });
  const tokensBtn = $("[data-tokens]", slot);       // access tokens for CI pipelines (GAP-16)
  if (tokensBtn) tokensBtn.addEventListener("click", () => { menu.hidden = true; tokensScreen(); });
  noticeSwitch($("[data-jobnotice]", slot));        // tell me when my jobs end (FEA-11)
  $("[data-signout]", slot).addEventListener("click", signOut);
  const outAll = $("[data-signout-all]", slot);
  if (outAll) outAll.addEventListener("click", async () => {
    menu.hidden = true;
    try { if (await signOutEverywhere(user.name, true)) { forgetKept(); location.reload(); } } catch (e) { toast(errorText(e), "bad"); }
  });
  const sel = $("#projectSelect", slot);
  if (sel) sel.addEventListener("change", async () => {
    try {
      await api("/api/session/project", { method: "POST", body: { project: sel.value } });
      access.project = sel.value;
      location.hash = "#/";
      location.reload();
    } catch (err) { toast(errorText(err), "bad"); sel.value = user.project; }
  });
}

// ---------------- Administration › Users ----------------

// "Sign-ins last 12 hours and end sooner after 120 minutes idle": the real settings the server sends (auth.session_limits).
function signInLength(s) {
  const hours = (s && s.hours) || 12, idle = (s && s.idle_minutes) || 0;
  const h = `${Number(hours.toFixed(2))} ${hours === 1 ? "hour" : "hours"}`;
  return `Sign-ins last ${h}` + (idle ? ` and end sooner after ${Number(idle)} minutes idle` : " and are not ended by idle time");
}

// opts.admin: what an administrator is called here (the standalone builder: "Administrator").
export async function usersAdmin(page, ctx, opts = {}) {
  const ADMIN = opts.admin || "Platform admin";
  page.innerHTML = `<h1>Users</h1><p class="sub">Who may use the platform, and what they may do in each project</p><span class="spin"></span>`;
  let d;
  let showArchived = false;      // GAP-90: archived people are hidden unless asked for
  try { d = await api("/api/users?archived=1"); }
  catch (e) { page.innerHTML = `<h1>Users</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  render(d);

  function render(data) {
    d = data;
    const roleName = Object.fromEntries(d.roles.map((r) => [r.id, r.name]));
    const projects = d.projects.filter((p) => !p.archived);
    const projectName = Object.fromEntries(d.projects.map((p) => [p.id, p.name]));
    const me = ctx.user && ctx.user.name;
    const status = (u) => u.archived ? '<span class="badge bad" title="Cannot sign in; everything they did stays">archived</span>'
      : u.disabled ? '<span class="badge bad">disabled</span>'
      : u.must_change ? '<span class="badge warn" title="Chooses a new password at the next sign-in">new password due</span>'
      : '<span class="badge ok">active</span>';
    const roleOptions = (sel) => `<option value="">— no access —</option>${d.roles.map((r) =>
      `<option value="${esc(r.id)}" ${r.id === sel ? "selected" : ""}>${esc(r.name)}</option>`).join("")}`;
    page.innerHTML = `<h1>Users</h1>
      <p class="sub">${d.auth ? "Sign-in is on: every action is recorded with the person who did it." : "Sign-in is off: the platform is open on this machine and actions are recorded as “local”."}</p>
      ${d.auth ? `<div class="toolbar"><label><input type="checkbox" data-show-archived ${showArchived ? "checked" : ""}> Show archived people (${d.users.filter((x) => x.archived).length})</label></div>
      <div class="card">${table([
        { label: "Name", html: (u) => `<b>${esc(u.name)}</b>${u.name === me ? ' <span class="badge over">you</span>' : ""}
            ${u.display || u.email ? `<div class="small muted">${esc(u.display)}${u.display && u.email ? " · " : ""}${esc(u.email)}</div>` : ""}` },
        { label: "Projects and roles", html: (u) => Object.entries(u.projects).map(([p, r]) =>
            `<span class="badge" title="Role in ${esc(projectName[p] || p)}">${esc(projectName[p] || p)} · ${esc(roleName[r] || r)}</span>`).join(" ")
            || `<span class="small muted">${u.platform_admin ? "every project, as platform administrator" : "none"}</span>` },
        { label: ADMIN, html: (u) => `<input type="checkbox" data-admin="${esc(u.name)}" ${u.platform_admin ? "checked" : ""}
            title="May do everything in every project, and manage users, roles, projects and the platform">` },
        { label: "Status", html: status },
        { label: "Last sign-in", value: (u) => when(u.last_login) },
        { label: "Signed in now / last active", html: (u) => `${u.signed_in ? '<span class="badge ok">signed in now</span> ' : ""}${u.last_active ? `<span class="small muted">${esc(when(u.last_active))}</span>` : '<span class="small muted">—</span>'}` },
        { label: "", html: (u) => `<button class="btn sm" data-projects="${esc(u.name)}">Projects…</button>
            <button class="btn sm" data-pw="${esc(u.name)}">${u.name === me ? "Change password" : "Reset password"}</button>
            ${u.mfa ? `<button class="btn sm" data-mfareset="${esc(u.name)}" title="A lost phone: they set up the app again at the next sign-in">Reset two-step</button>` : ""}
            ${u.platform_admin || u.company_link ? `<button class="btn sm" data-companylink="${esc(u.name)}" data-on="${u.company_link ? 0 : 1}"
              title="${u.company_link ? "Stop the company sign-in for this account and unlink its company account" : "A platform administrator's account is never matched by email alone: allow the company sign-in with a verified email"}">${u.company_link ? "Stop company sign-in" : "Allow company sign-in"}</button>` : ""}
            <button class="btn sm" data-signoutall="${esc(u.name)}" title="Ends every sign-in of this person; their account and password stay. Access tokens are not signed out">Sign out everywhere</button>
            ${u.name === me ? "" : `<button class="btn sm" data-disable="${esc(u.name)}" data-on="${u.disabled ? 0 : 1}">${u.disabled ? "Enable" : "Disable"}</button>
              ${u.archived ? `<button class="btn sm" data-restore="${esc(u.name)}">Restore</button>`
                : `<button class="btn sm" data-archive="${esc(u.name)}" title="They cannot sign in; their history stays and they can be restored">Archive</button>`}`}` }],
        showArchived ? d.users : d.users.filter((x) => !x.archived))}</div>` : ""}
      <div class="card"><h2>${d.auth ? "Add a user" : "Create the first administrator"}</h2>
        ${d.auth ? `<p class="small">The password you give is temporary: the person chooses their own at the first sign-in.</p>`
          : `<p class="small">Creating the first administrator turns sign-in on for everyone, and signs you in as that platform administrator. Keep the password safe: there is no reset without an administrator.</p>`}
        <div class="toolbar" style="flex-wrap:wrap">
          <label>Name<input data-new-name size="16" autocomplete="off"></label>
          ${d.auth ? `<label>Full name<input data-new-display size="18" autocomplete="off"></label>
            <label>Email<input data-new-email size="20" autocomplete="off"></label>` : ""}
          <label>${d.auth ? "Temporary password" : "Password"}<input data-new-pw type="password" size="16" autocomplete="new-password" placeholder="at least 8 characters"></label>
          ${d.auth ? `<label>Project<select data-new-project>${projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select></label>
            <label>Role<select data-new-role>${roleOptions("test_engineer")}</select></label>
            <label title="May do everything in every project, and manage the platform"><input type="checkbox" data-new-admin> Platform administrator</label>` : ""}
          <button class="btn primary" data-create>${d.auth ? "Add" : "Create and turn sign-in on"}</button></div></div>
      ${d.auth && !opts.noGroups ? `<div class="card" data-groups><span class="spin"></span></div>
        <div class="card" data-identity><span class="spin"></span></div>` : ""}
      <p class="small muted">A person holds one role in each of their projects, and may also get roles from their groups; what a role allows is in Administration › Roles.
        <b>Platform administrators</b> may do everything in every project and manage users, roles, projects, frameworks and platform settings.
        Passwords are stored only as salted hashes. Ten wrong passwords lock a name for five minutes.
        ${signInLength(d.session)} (Platform settings › Sign-in).</p>`;

    const change = async (name, body, done) => {
      try { render(await api(`/api/users/${enc(name)}`, { method: "PUT", body })); toast(done, "ok"); }
      catch (e) { toast(errorText(e), "bad"); render(d); }
    };
    $$("[data-admin]", page).forEach((c) => c.addEventListener("change", async () => {
      const who = c.dataset.admin, on = c.checked, own = who === me;
      const ask = on ? `Make ${who} a platform administrator? They may do everything in every project and manage users, roles, projects and the platform.`
        : own ? `Take the platform administrator right from yourself? You lose it now and cannot give it back to yourself: only another platform administrator can.`
        : `Take the platform administrator right from ${who}? They can no longer manage users, roles, projects or the platform.`;
      if (!(await confirmDialog(ask, on ? "Make administrator" : "Take the right", { danger: !on }))) { render(d); return; }
      change(who, { platform_admin: on }, on ? "Now a platform administrator" : "No longer a platform administrator");
    }));
    $$("[data-disable]", page).forEach((b) => b.addEventListener("click", async () => {
      const off = b.dataset.on === "1";
      if (off && !(await confirmDialog(`Disable ${b.dataset.disable}? They are signed out and cannot sign in; their history stays.`, "Disable", { danger: true }))) return;
      change(b.dataset.disable, { disabled: off }, off ? "User disabled" : "User enabled");
    }));
    $$("[data-companylink]", page).forEach((b) => b.addEventListener("click", () => {
      const on = b.dataset.on === "1";
      change(b.dataset.companylink, { company_link: on }, on ? "Company sign-in allowed" : "Company sign-in stopped");
    }));
    $$("[data-mfareset]", page).forEach((b) => b.addEventListener("click", async () => {
      if (!(await confirmDialog(`Reset the two-step sign-in of ${b.dataset.mfareset}? They are signed out, and sign in with the password alone until they set up an app again.`, "Reset", { danger: true }))) return;
      change(b.dataset.mfareset, { mfa_reset: true }, "Two-step sign-in reset");
    }));
    $$("[data-pw]", page).forEach((b) => b.addEventListener("click", () => {
      const own = b.dataset.pw === me;
      const dlg = dialog(`<h2>${own ? "Change your password" : `Reset the password of ${esc(b.dataset.pw)}`}</h2>
        <p class="small">${own ? "You are signed out now and sign in with this password; you then choose your own."
          : `A temporary password: ${esc(b.dataset.pw)} chooses their own at the next sign-in, and is signed out now.`}</p>
        <label style="display:block">Temporary password<input type="password" data-p autocomplete="new-password" style="width:100%" placeholder="at least 8 characters"></label>
        <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-ok>${own ? "Change" : "Reset"}</button><button class="btn" data-close>Cancel</button></div>`);
      $("[data-ok]", dlg.el).addEventListener("click", async () => {
        try {
          render(await api(`/api/users/${enc(b.dataset.pw)}`, { method: "PUT", body: { password: $("[data-p]", dlg.el).value } }));
          dlg.close(); toast(own ? "Password changed" : "Password reset", "ok");
        } catch (e) { toast(errorText(e), "bad"); }
      });
    }));
    $$("[data-projects]", page).forEach((b) => b.addEventListener("click", () => {
      const u = d.users.find((x) => x.name === b.dataset.projects);
      const dlg = dialog(`<h2>Projects of ${esc(u.name)}</h2>
        <p class="small">The role in each project; “no access” leaves the project.${u.platform_admin ? " As a platform administrator they may open every project anyway." : ""}</p>
        ${table([{ label: "Project", value: (p) => p.name },
                 { label: "Role", html: (p) => `<select data-role="${esc(p.id)}">${roleOptions(u.projects[p.id])}</select>` }], projects)}
        <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-ok>Save</button><button class="btn" data-close>Cancel</button></div>`);
      $("[data-ok]", dlg.el).addEventListener("click", async () => {
        try {
          for (const s of $$("[data-role]", dlg.el)) {
            const pid = s.dataset.role, was = u.projects[pid] || "";
            if (s.value === was) continue;
            if (s.value) await api(`/api/projects/${enc(pid)}/members/${enc(u.name)}`, { method: "PUT", body: { role: s.value } });
            else await api(`/api/projects/${enc(pid)}/members/${enc(u.name)}/remove`, { method: "POST", body: {} });
          }
          dlg.close(); toast("Projects saved", "ok");
          render(await api("/api/users"));
        } catch (e) { toast(errorText(e), "bad"); }
      });
    }));
    $$("[data-archive]", page).forEach((b) => b.addEventListener("click", async () => {
      if (!(await confirmDialog(`Archive ${b.dataset.archive}? They are signed out and cannot sign in, and their access tokens and password links stop working. Everything they did stays, and you can restore them.`, "Archive", { danger: true }))) return;
      try { render(await api(`/api/users/${enc(b.dataset.archive)}/archive`, { method: "POST", body: {} })); toast("User archived", "ok"); }
      catch (e) { toast(errorText(e), "bad"); }
    }));
    $$("[data-signoutall]", page).forEach((b) => b.addEventListener("click", async () => {
      const who = b.dataset.signoutall;
      try {
        if (!(await signOutEverywhere(who, who === me))) return;
        if (who === me) { forgetKept(); location.reload(); return; }       // one's own sign-in ended too: the sign-in screen
        render(await api("/api/users?archived=1")); toast("Signed out everywhere", "ok");
      } catch (e) { toast(errorText(e), "bad"); }
    }));
    $$("[data-restore]", page).forEach((b) => b.addEventListener("click", async () => {
      if (!(await confirmDialog(`Restore ${b.dataset.restore}? They can sign in again, and their access tokens work again.`, "Restore"))) return;
      try { render(await api(`/api/users/${enc(b.dataset.restore)}/restore`, { method: "POST", body: {} })); toast("User restored", "ok"); }
      catch (e) { toast(errorText(e), "bad"); }
    }));
    $("[data-show-archived]", page)?.addEventListener("change", (ev) => { showArchived = ev.target.checked; render(d); });
    $("[data-create]", page).addEventListener("click", async () => {
      const body = { name: $("[data-new-name]", page).value.trim(), password: $("[data-new-pw]", page).value };
      if (d.auth) {
        Object.assign(body, { display: $("[data-new-display]", page).value.trim(), email: $("[data-new-email]", page).value.trim(),
          platform_admin: $("[data-new-admin]", page).checked });
        if ($("[data-new-role]", page).value) Object.assign(body, { project: $("[data-new-project]", page).value, role: $("[data-new-role]", page).value });
      }
      try {
        const r = await api("/api/users", { method: "POST", body });
        if (!d.auth) { location.reload(); return; }
        render(r); toast("User added", "ok");
      } catch (e) { toast(errorText(e), "bad"); }
    });
    const box = $("[data-groups]", page);
    if (box) api("/api/groups").then((g) => groupsCard(box, g)).catch((e) => { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; });
    const idBox = $("[data-identity]", page);
    if (idBox) api("/api/identity").then((x) => identityCard(idBox, x)).catch((e) => { idBox.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; });
  }
}

// Company sign-in (OpenID Connect) and directory sync (SCIM) settings (GAP-25); the secrets are never shown again.
function identityCard(box, x) {
  const o = x.oidc;
  box.innerHTML = `<h2>Company sign-in</h2>
    <p class="small">${x.on.oidc ? "On: the sign-in screen offers it." : "Off: turn on Platform settings › Sign-in › Company sign-in."}
      People are matched by a verified email; a first sign-in adds them with no project rights unless a group maps one of their directory groups.
      It needs the address people open VALIQE at (Administration › Notifications › Links in the messages); register that address followed by <code>/api/oidc/callback</code> at the company's sign-in service.</p>
    <div class="toolbar" style="flex-wrap:wrap">
      <label>Issuer address<input data-iss value="${esc(o.issuer)}" size="34" placeholder="https://…"></label>
      <label>Client id<input data-cid value="${esc(o.client_id)}" size="24"></label>
      <label>Client secret<input data-csec type="password" size="18" autocomplete="new-password" placeholder="${o.client_secret ? "kept: type to replace" : ""}"></label>
      <label>Button text<input data-lbl value="${esc(o.label)}" size="16"></label>
      <label title="The ID token claim listing the person's directory groups">Group claim<input data-claim value="${esc(o.group_claim)}" size="10"></label>
      <button class="btn primary" data-save>Save</button></div>
    <div data-scim></div>`;
  $("[data-save]", box).addEventListener("click", async () => {
    const oidc = { issuer: $("[data-iss]", box).value.trim(), client_id: $("[data-cid]", box).value.trim(),
      client_secret: $("[data-csec]", box).value, label: $("[data-lbl]", box).value.trim(), group_claim: $("[data-claim]", box).value.trim() };
    try { identityCard(box, await api("/api/identity", { method: "PUT", body: { oidc } })); toast("Company sign-in saved", "ok"); }
    catch (e) { toast(errorText(e), "bad"); }
  });
  scimCard($("[data-scim]", box), x);
}

// Directory sync (SCIM 2.0): the company directory keeps users and groups with a token made here, shown once.
function scimCard(box, x, fresh = "") {
  box.innerHTML = `<h3>Directory sync</h3>
    <p class="small">${x.on.scim ? "On" : "Off: turn on Platform settings › Sign-in › Directory sync"}. The directory's address:
      <code>${esc(location.origin)}${esc(x.scim.base)}</code>, with the token as a bearer token.
      Users it adds have no project rights; give its groups their roles in the Groups list above.
      It changes only the company's people (added by it or by the company sign-in, or linked to a company account), never a platform administrator.</p>
    ${fresh ? `<div class="note ok">The new token (copy it now: it is not shown again):<pre class="small" style="user-select:all">${esc(fresh)}</pre></div>` : ""}
    <div class="toolbar"><span class="small muted">${x.scim.token ? "A token is set." : "No token yet."}</span>
      <button class="btn" data-newtok>${x.scim.token ? "Replace the token" : "Make a token"}</button>
      ${x.scim.token ? `<button class="btn" data-deltok>Remove the token</button>` : ""}</div>`;
  $("[data-newtok]", box).addEventListener("click", async () => {
    if (x.scim.token && !(await confirmDialog("Replace the token? The directory stops syncing until it has the new one.", "Replace", { danger: true }))) return;
    try { const r = await api("/api/identity/scim-token", { method: "POST", body: {} }); scimCard(box, r, r.new_token); }
    catch (e) { toast(errorText(e), "bad"); }
  });
  const del = $("[data-deltok]", box);
  if (del) del.addEventListener("click", async () => {
    if (!(await confirmDialog("Remove the token? Directory sync stops.", "Remove", { danger: true }))) return;
    try { scimCard(box, await api("/api/identity/scim-token/remove", { method: "POST", body: {} })); toast("Token removed", "ok"); }
    catch (e) { toast(errorText(e), "bad"); }
  });
}

// Groups (GAP-25): members and a role per project; a person may do what their own role and their groups' roles allow.
function groupsCard(box, g) {
  const roleName = Object.fromEntries(g.roles.map((r) => [r.id, r.name]));
  const projectName = Object.fromEntries(g.projects.map((p) => [p.id, p.name]));
  box.innerHTML = `<h2>Groups</h2>
    <p class="small">${g.enabled ? "A group's members get the group's role in each of its projects, besides their own role."
      : "Groups are kept but give no rights: turn on Platform settings › Sign-in › Groups give rights."}</p>
    ${table([
      { label: "Group", html: (x) => `<b>${esc(x.name)}</b>${x.description ? `<div class="small muted">${esc(x.description)}</div>` : ""}` },
      { label: "Members", html: (x) => x.members.map((m) => `<span class="badge">${esc(m)}</span>`).join(" ") || '<span class="small muted">none</span>' },
      { label: "Projects and roles", html: (x) => Object.entries(x.roles).map(([p, r]) =>
          `<span class="badge">${esc(projectName[p] || p)} · ${esc(roleName[r] || r)}</span>`).join(" ") || '<span class="small muted">none</span>' },
      { label: "Company directory groups", value: (x) => x.external.join(", ") },
      { label: "", html: (x) => `<button class="btn sm" data-gedit="${esc(x.id)}">Edit…</button> <button class="btn sm" data-gdel="${esc(x.id)}">Delete</button>` },
    ], g.groups, { empty: "No groups yet." })}
    <div class="toolbar" style="margin-top:8px"><button class="btn" data-gadd>Add a group…</button></div>`;
  const reload = async (r) => groupsCard(box, r || await api("/api/groups"));
  $("[data-gadd]", box).addEventListener("click", () => editGroup(null));
  $$("[data-gedit]", box).forEach((b) => b.addEventListener("click", () => editGroup(g.groups.find((x) => x.id === b.dataset.gedit))));
  $$("[data-gdel]", box).forEach((b) => b.addEventListener("click", async () => {
    if (!(await confirmDialog("Delete the group? Its members keep their own roles.", "Delete", { danger: true }))) return;
    try { await reload(await api(`/api/groups/${enc(b.dataset.gdel)}/delete`, { method: "POST", body: {} })); toast("Group deleted", "ok"); }
    catch (e) { toast(errorText(e), "bad"); }
  }));

  function editGroup(x) {
    const roleOptions = (sel) => `<option value="">— none —</option>${g.roles.map((r) =>
      `<option value="${esc(r.id)}" ${r.id === sel ? "selected" : ""}>${esc(r.name)}</option>`).join("")}`;
    const dlg = dialog(`<h2>${x ? `Group ${esc(x.name)}` : "Add a group"}</h2>
      <label style="display:block">Name<input data-gn value="${esc(x ? x.name : "")}" style="width:100%"></label>
      <label style="display:block">Description<input data-gd value="${esc(x ? x.description : "")}" style="width:100%"></label>
      <label style="display:block" title="People whose company sign-in lists one of these groups join this group">Company directory groups (comma separated)
        <input data-ge value="${esc(x ? x.external.join(", ") : "")}" style="width:100%"></label>
      <h3>Members</h3><div style="max-height:180px;overflow:auto">${g.users.map((u) =>
        `<label style="display:block"><input type="checkbox" data-gm="${esc(u)}" ${x && x.members.includes(u) ? "checked" : ""}> ${esc(u)}</label>`).join("")}</div>
      <h3>Role in each project</h3>${table([{ label: "Project", value: (p) => p.name },
        { label: "Role", html: (p) => `<select data-gr="${esc(p.id)}">${roleOptions(x && x.roles[p.id])}</select>` }], g.projects)}
      <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-ok>Save</button><button class="btn" data-close>Cancel</button></div>`, { wide: true });
    $("[data-ok]", dlg.el).addEventListener("click", async () => {
      const body = { name: $("[data-gn]", dlg.el).value.trim(), description: $("[data-gd]", dlg.el).value.trim(),
        external: $("[data-ge]", dlg.el).value, members: $$("[data-gm]", dlg.el).filter((c) => c.checked).map((c) => c.dataset.gm) };
      try {
        let r = x ? await api(`/api/groups/${enc(x.id)}`, { method: "PUT", body }) : await api("/api/groups", { method: "POST", body });
        const gid = x ? x.id : r.created;
        for (const s of $$("[data-gr]", dlg.el)) {
          const pid = s.dataset.gr, was = (x && x.roles[pid]) || "";
          if (s.value === was) continue;
          r = s.value ? await api(`/api/groups/${enc(gid)}/roles/${enc(pid)}`, { method: "PUT", body: { role: s.value } })
            : await api(`/api/groups/${enc(gid)}/roles/${enc(pid)}/remove`, { method: "POST", body: {} });
        }
        dlg.close(); toast("Group saved", "ok"); await reload(r);
      } catch (e) { toast(errorText(e), "bad"); }
    });
  }
}
