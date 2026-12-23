// Notifications: which Microsoft Teams, Slack and Zoom channels are sent a run's result, and when (the notify
// package). The same screen for a project (Project settings › Notifications), the platform's default channels
// (Administration › Notifications) and a scenario folder (the standalone builder's Notifications). A webhook URL or
// token is never shown back: the URL's host and last characters only.

import { api, esc, pill, when, table, toast, confirmDialog, errorText, $, $$ } from "../ui.js";

const HOWTO = {
  teams: `<b>Microsoft Teams</b>: open the channel, <b>•••</b> › <b>Workflows</b> › <i>Post to a channel when a webhook request is received</i>
    (or <i>Send webhook alerts to a channel</i>), name it, copy the URL.`,
  slack: `<b>Slack</b>: at api.slack.com/apps, <i>Create New App</i> › <i>From scratch</i> in the workspace, open <b>Incoming Webhooks</b>, switch them on,
    <i>Add New Webhook to Workspace</i>, choose the channel, copy the URL (https://hooks.slack.com/services/…).`,
  zoom: `<b>Zoom Team Chat</b>: add the <b>Incoming Webhook</b> app from the Zoom App Marketplace; in the channel type <span class="mono">/inc connect &lt;a name&gt;</span>.
    The chatbot answers with the <b>endpoint URL</b> and a <b>verification token</b>: paste both.`,
};

// base: the API (GET / PUT, POST <base>/test); perm: who may change it; linkBase: the address field is shown (a
// string: what is opened there, "the portal" by default); intro: a sentence on whose runs these are.
export async function notificationChannels(box, { base, perm, linkBase = false, intro = "" }) {
  box.innerHTML = '<span class="spin"></span>';
  let d;
  try { d = await api(base); }
  catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  if (d.missing) { box.innerHTML = `<h2>Notifications</h2><div class="note warn">${esc(d.missing)}</div>`; return; }
  const services = Object.entries(d.options.service);
  const results = Object.entries(d.options.results);
  const whens = Object.entries(d.options.when);
  const needsToken = (s) => (d.options.token || []).includes(s);
  let editing = null;                 // the channel being edited: an index, "new", or null

  const resultsText = (c) => !c.results || !c.results.length || results.length === 1 ? "All"
    : c.results.map((r) => d.options.results[r] || r).join(", ");

  async function saveAll(channels, extra = {}, done = "Saved") {
    try {
      d = await api(base, { method: "PUT", body: { channels, ...extra } });
      editing = null;
      toast(done, "ok");
      draw();
      return true;
    } catch (e) { toast(errorText(e), "bad"); return false; }
  }
  // the saved channels as the API takes them back (no url or token: each keeps its own)
  const saved = () => d.channels.map(({ id, service, name, when: w, results: r, enabled }) => ({ id, service, name, when: w, results: r, enabled }));

  async function test(body, button) {
    button.disabled = true;
    const label = button.textContent;
    button.textContent = "Sending…";
    try {
      await api(`${base}/test`, { method: "POST", body });
      toast("Test message sent: look in the channel", "ok");
    } catch (e) { toast(errorText(e), "bad"); }
    button.disabled = false;
    button.textContent = label;
  }

  function form(c) {
    const isNew = !c.id;
    const service = c.service || "teams";
    return `<div class="card" data-form style="margin:12px 0;max-width:780px">
      <h2 style="margin-top:0">${isNew ? "Add a channel" : `Edit ${esc(c.name)}`}</h2>
      <style>.ntform{display:grid;grid-template-columns:1fr 1fr;gap:12px 16px;align-items:end}
        .ntform>label:not(.check){display:flex;flex-direction:column;gap:4px}.ntform input:not([type=checkbox]),.ntform select{width:100%}
        .ntform .wide{grid-column:1/-1}</style>
      <div class="ntform">
        <label>Service<select data-f="service">${services.map(([k, v]) => `<option value="${k}" ${k === service ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>
        <label>Name<input data-f="name" value="${esc(c.name || "")}" maxlength="60" placeholder="QE results" autocomplete="off"></label>
        <label class="wide">Webhook URL${isNew ? "" : ` <span class="small muted">(saved: ${esc(c.webhook)}; empty keeps it)</span>`}
          <input data-f="url" type="password" autocomplete="off" placeholder="https://…" spellcheck="false"></label>
        <label class="wide" data-tokenbox ${needsToken(service) ? "" : "hidden"}>Verification token${c.token ? ' <span class="small muted">(saved; empty keeps it)</span>' : ""}
          <input data-f="token" type="password" autocomplete="off" spellcheck="false"></label>
        <label>Send a message<select data-f="when">${whens.map(([k, v]) => `<option value="${k}" ${k === (c.when || "always") ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>
        <label class="check"><input type="checkbox" data-f="enabled" ${c.enabled === false ? "" : "checked"}> On</label>
        ${results.length > 1 ? `<fieldset class="wide" style="border:0;padding:0;margin:0"><legend class="small">Of these results (none ticked: all)</legend>
          ${results.map(([k, v]) => `<label class="check"><input type="checkbox" data-r value="${k}" ${c.results && c.results.includes(k) ? "checked" : ""}> ${esc(v)}</label>`).join(" ")}</fieldset>` : ""}
        <p class="small muted wide" data-howto style="margin:0">${HOWTO[service] || ""}</p>
      </div>
      <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-fsave>Save channel</button>
        <button class="btn" data-ftest>Send a test message</button><button class="btn" data-fcancel>Cancel</button></div></div>`;
  }

  function draw() {
    const own = d.channels;
    const fallback = d.default && !own.length
      ? `<div class="note">This project has no channels of its own: its runs go to the platform's default channels
          (${d.default.length ? d.default.map((c) => esc(c.name)).join(", ") : "none set yet"}).</div>` : "";
    box.innerHTML = `<h2>Notifications</h2>
      <p class="small">${intro} When a run ends, each channel is sent its result in Microsoft Teams, Slack or Zoom: passed, failed and skipped,
        how long it took, who started it, the failed tests or steps with why, and a link to the run.</p>
      ${fallback}
      ${table([
        { label: "Channel", html: (c) => `<b>${esc(c.name)}</b>` },
        { label: "Service", value: (c) => d.options.service[c.service] || c.service },
        { label: "Sends", value: (c) => d.options.when[c.when] || c.when },
        ...(results.length > 1 ? [{ label: "Results", value: resultsText }] : []),
        { label: "Webhook", html: (c) => `<span class="mono small">${esc(c.webhook)}</span>${c.token ? ' <span class="small muted">+ token</span>' : ""}` },
        { label: "On", html: (c) => c.enabled ? '<span class="badge ok">on</span>' : '<span class="badge">off</span>' },
        { label: "", html: (c) => `<div class="toolbar" style="justify-content:flex-end">
            <button data-perm="${perm}" class="btn sm" data-test="${esc(c.id)}">Test</button>
            <button data-perm="${perm}" class="btn sm" data-edit="${esc(c.id)}">Edit</button>
            <button data-perm="${perm}" class="btn sm danger" data-del="${esc(c.id)}">Remove</button></div>` }],
        own, { empty: "No channels yet." })}
      <div data-formbox>${editing === "new" ? form({}) : editing !== null ? form(own[editing]) : ""}</div>
      ${editing === null ? `<div class="toolbar" style="margin-top:10px"><button data-perm="${perm}" class="btn primary" data-add ${own.length >= 20 ? "disabled" : ""}>+ Add a channel</button></div>` : ""}
      ${linkBase ? `<h3 style="margin-top:20px">Links in the messages</h3>
        <div class="toolbar"><label style="flex:1">Address people open ${esc(linkBase === true ? "the portal" : linkBase)} at
          <input data-link value="${esc(d.link_base || "")}" placeholder="${esc(d.link_default)}" style="width:100%" spellcheck="false"></label>
          <button data-perm="${perm}" class="btn" data-savelink>Save</button></div>
        <p class="small muted">The buttons in a message open the run here. Empty: ${esc(d.link_default)}, which opens on this machine only.</p>` : ""}
      <details style="margin-top:12px"><summary><b>How to connect a channel</b></summary>
        <ul class="small">${Object.keys(d.options.service).map((s) => `<li>${HOWTO[s] || esc(s)}</li>`).join("")}</ul>
        <p class="small muted">A webhook URL (and Zoom's token) lets anyone who has it post to the channel: it is kept on this server only, never shown again in full.
          Messages go out from this machine, so it needs to reach the service (directly or through the company proxy).</p></details>
      <h3 style="margin-top:20px">Last messages</h3>
      ${table([
        { label: "When", value: (s) => when(s.at) },
        { label: "Run", html: (s) => `${esc(s.title)} <span class="small muted">${esc(s.kind || "")}</span>` },
        { label: "Result", html: (s) => pill(s.outcome) },
        { label: "Channel", html: (s) => `${esc(s.channel)} <span class="small muted">${esc(d.options.service[s.service] || s.service || "")}</span>` },
        { label: "Message", html: (s) => s.sent ? '<span class="badge ok">sent</span>'
          : s.error ? `<span class="bad-text small">${esc(s.error)}</span>` : `<span class="small muted">${esc(s.reason || "not sent")}</span>` }],
        d.sent || [], { empty: "None yet: messages show here when runs end." })}`;
    bind();
  }

  function bind() {
    const add = $("[data-add]", box);
    if (add) add.addEventListener("click", () => { editing = "new"; draw(); $("[data-f=name]", box).focus(); });
    $$("[data-edit]", box).forEach((b) => b.addEventListener("click", () => {
      editing = d.channels.findIndex((c) => c.id === b.dataset.edit); draw();
    }));
    $$("[data-test]", box).forEach((b) => b.addEventListener("click", () => test({ id: b.dataset.test }, b)));
    $$("[data-del]", box).forEach((b) => b.addEventListener("click", async () => {
      const c = d.channels.find((x) => x.id === b.dataset.del);
      if (!(await confirmDialog(`Remove the channel ${c.name}? It is sent no more messages.`, "Remove", { danger: true }))) return;
      saveAll(saved().filter((x) => x.id !== c.id), {}, "Channel removed");
    }));
    const link = $("[data-savelink]", box);
    if (link) link.addEventListener("click", () => saveAll(saved(), { link_base: $("[data-link]", box).value.trim() }));
    const f = $("[data-form]", box);
    if (!f) return;
    const service = $("[data-f=service]", f);
    service.addEventListener("change", () => {
      $("[data-tokenbox]", f).hidden = !needsToken(service.value);
      $("[data-howto]", f).innerHTML = HOWTO[service.value] || "";
    });
    const value = () => {
      const ticked = $$("[data-r]:checked", f).map((x) => x.value);
      const v = { service: service.value, name: $("[data-f=name]", f).value.trim(), when: $("[data-f=when]", f).value,
        results: ticked.length ? ticked : null, enabled: $("[data-f=enabled]", f).checked };
      const url = $("[data-f=url]", f).value.trim();
      const token = $("[data-f=token]", f).value.trim();
      if (url) v.url = url;
      if (token && needsToken(v.service)) v.token = token;
      return v;
    };
    $("[data-fcancel]", f).addEventListener("click", () => { editing = null; draw(); });
    $("[data-ftest]", f).addEventListener("click", (e) => {
      const v = value();
      if (v.url) test({ service: v.service, url: v.url, token: v.token || "" }, e.target);
      else if (editing !== "new") test({ id: d.channels[editing].id }, e.target);
      else toast("Paste the channel's webhook URL first", "bad");
    });
    $("[data-fsave]", f).addEventListener("click", () => {
      const v = value();
      const list = saved();
      if (editing === "new") list.push(v);
      else list[editing] = { ...list[editing], ...v };
      saveAll(list, {}, editing === "new" ? "Channel added" : "Channel saved");
    });
  }

  draw();
}

// Which events a project sends where (GAP-17): each event x channel a yes / no (only yes sends), the email recipients
// and the webhook (its address shown masked, its signing secret never shown). base: the API (GET / PUT, POST
// <base>/test {channel}); perm: who may change it.
export async function notificationEvents(box, { base, perm }) {
  box.innerHTML = '<span class="spin"></span>';
  let d;
  try { d = await api(base); }
  catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  const target = (c) => c === "email" ? (d.email.to.length ? d.email.to.join(", ") : "no recipients yet")
    : c === "webhook" ? (d.webhook.set ? d.webhook.url + (d.webhook.signed ? " (signed)" : "") : "no address yet")
    : "the channels below";
  const field = "display:flex;flex-direction:column;gap:4px";

  function draw() {
    box.innerHTML = `<h2>What is sent where</h2>
      <p class="small">Each event is sent to a channel only where it says <b>Yes</b>. A message that cannot be sent is listed under
        Last messages below; it never stops the run, build or crawl.</p>
      ${d.email.ready ? "" : '<div class="note warn">No mail server is set yet: a platform administrator sets it on Administration › Notifications.</div>'}
      <div class="table-wrap"><table class="table" data-grid><thead><tr><th>Event</th>${d.channels.map((c) => `<th>${esc(c.label)}
        <div class="small muted" style="font-weight:normal">${esc(target(c.id))}</div></th>`).join("")}</tr></thead>
        <tbody>${d.events.map((e) => `<tr><td><b>${esc(e.label)}</b></td>${d.channels.map((c) => `<td>
          <label class="check"><input type="checkbox" data-perm="${perm}" data-yes="${esc(e.id)}|${esc(c.id)}" ${e.send[c.id] ? "checked" : ""}><span>${e.send[c.id] ? "Yes" : "No"}</span></label>
          </td>`).join("")}</tr>`).join("")}</tbody></table></div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px 16px;max-width:780px;margin-top:12px">
        <label style="${field};grid-column:1/-1">Email recipients <span class="small muted">(commas between addresses)</span>
          <input data-to value="${esc(d.email.to.join(", "))}" spellcheck="false" autocomplete="off"></label>
        <label style="${field}">Webhook address${d.webhook.set ? ` <span class="small muted">(saved: ${esc(d.webhook.url)}; empty keeps it)</span>` : ""}
          <input data-hook type="password" placeholder="https://…" spellcheck="false" autocomplete="off"></label>
        <label style="${field}">Signing secret <span class="small muted">(optional${d.webhook.signed ? "; saved, empty keeps it" : ""})</span>
          <input data-secret type="password" spellcheck="false" autocomplete="new-password"></label>
      </div>
      <p class="small muted">A webhook is sent a JSON body: the event, project, title, outcome, failed tests and a link. With a signing secret, the
        header X-VALIQE-Signature is sha256= followed by the HMAC-SHA256 of the body, which the receiver checks with the same secret.</p>
      <div class="toolbar"><button class="btn primary" data-perm="${perm}" data-esave>Save</button>
        <button class="btn" data-perm="${perm}" data-etest="email">Send a test email</button>
        <button class="btn" data-perm="${perm}" data-etest="webhook">Send a test to the webhook</button>
        ${d.webhook.set ? `<button class="btn danger" data-perm="${perm}" data-eremove>Remove the webhook</button>` : ""}</div>
      <h3 style="margin-top:20px">Last messages by email and webhook</h3>
      ${table([
        { label: "When", value: (s) => when(s.at) },
        { label: "Message", value: (s) => s.title },
        { label: "Channel", value: (s) => (d.channels.find((c) => c.id === s.channel) || {}).label || s.channel },
        { label: "Sent", html: (s) => s.sent ? `<span class="badge ok">sent</span> <span class="small muted">${esc(s.to || "")}</span>`
          : `<span class="bad-text small">${esc(s.error)}</span>` }],
        d.sent || [], { empty: "None yet." })}`;
    bind();
  }

  async function save(extra = {}) {
    const events = {};
    $$("[data-yes]", box).forEach((x) => { const [e, c] = x.dataset.yes.split("|"); (events[e] = events[e] || {})[c] = x.checked; });
    const webhook = { url: $("[data-hook]", box).value.trim(), secret: $("[data-secret]", box).value.trim(), ...extra };
    try {
      d = await api(base, { method: "PUT", body: { events, email: { to: $("[data-to]", box).value }, webhook } });
      toast("Saved", "ok");
      draw();
    } catch (e) { toast(errorText(e), "bad"); }
  }

  function bind() {
    $$("[data-yes]", box).forEach((x) => x.addEventListener("change", () => { x.nextElementSibling.textContent = x.checked ? "Yes" : "No"; }));
    $("[data-esave]", box).addEventListener("click", () => save());
    const remove = $("[data-eremove]", box);
    if (remove) remove.addEventListener("click", async () => {
      if (await confirmDialog("Remove the webhook and its signing secret? No event is sent to it any more.", "Remove", { danger: true })) save({ remove: true });
    });
    $$("[data-etest]", box).forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      try { const r = await api(`${base}/test`, { method: "POST", body: { channel: b.dataset.etest } }); toast(`Test sent to ${r.to}`, "ok"); }
      catch (e) { toast(errorText(e), "bad"); }
      b.disabled = false;
    }));
  }

  draw();
}

// Administration › Notifications: the mail (SMTP) server email notifications go out through (GAP-17). The password is
// kept in the git-ignored alerts.secrets.json and never shown.
async function mailServer(box) {
  let d;
  try { d = await api("/api/notifications/smtp"); }
  catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  const field = "display:flex;flex-direction:column;gap:4px";
  const names = { starttls: "STARTTLS", ssl: "SSL/TLS", none: "None" };
  box.innerHTML = `<h2>Mail server</h2>
    <p class="small">Email notifications go out through this server. Each project chooses which events are sent by email, and to whom,
      on its Project settings › Notifications.</p>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px 16px;max-width:780px">
      <label style="${field}">Host<input data-m="host" value="${esc(d.host)}" placeholder="smtp.example.com" spellcheck="false"></label>
      <label style="${field}">Port<input data-m="port" type="number" value="${esc(String(d.port))}"></label>
      <label style="${field}">Sender address<input data-m="sender" value="${esc(d.sender)}" placeholder="qe@example.com" spellcheck="false"></label>
      <label style="${field}">Security<select data-m="security">${d.options.security.map((s) => `<option value="${s}" ${s === d.security ? "selected" : ""}>${names[s] || s}</option>`).join("")}</select></label>
      <label style="${field}">User name<input data-m="username" value="${esc(d.username)}" autocomplete="off" spellcheck="false"></label>
      <label style="${field}">Password${d.password ? ' <span class="small muted">(saved; empty keeps it)</span>' : ""}
        <input data-m="password" type="password" autocomplete="new-password"></label>
    </div>
    <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-perm="platform" data-msave>Save</button></div>`;
  $("[data-msave]", box).addEventListener("click", async () => {
    const body = {};
    $$("[data-m]", box).forEach((x) => { body[x.dataset.m] = x.value.trim(); });
    try { await api("/api/notifications/smtp", { method: "PUT", body }); toast("Mail server saved", "ok"); mailServer(box); }
    catch (e) { toast(errorText(e), "bad"); }
  });
}

// Administration › Notifications: the platform's default channels and the address messages link to.
export async function notificationsAdmin(page) {
  page.innerHTML = `<h1>Notifications</h1>
    <p class="sub">Execution results to Microsoft Teams, Slack and Zoom, and the mail server for email</p>
    <div class="card" data-notify></div>
    <p class="small muted">A project's own channels are on its Project settings › Notifications; a project with none uses these.</p>
    <div class="card" data-mail style="margin-top:16px"></div>`;
  mailServer($("[data-mail]", page));
  return notificationChannels($("[data-notify]", page), { base: "/api/notifications", perm: "platform", linkBase: true,
    intro: "The default channels: the runs of every project that has no channels of its own." });
}
