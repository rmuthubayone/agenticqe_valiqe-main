"""
Ask: the page a person answers a flow change on, while the run waits.

The listener stops at a step whose element is gone and was not healed,
starts this page on 127.0.0.1 (and opens it), and polls it. The person
looks at the step and the test's browser, then:

    steps        does the new steps in the test's browser (recorded in
                 the page: scan/__init__.py's recorder) and continues -
                 the step is tried again; the steps are kept for Accept
    described    writes the missing step in plain words: Claude does it on
                 the test's page (describe.py), the step is tried again
    bug          the step fails as an application bug (1d)
    not_needed   the step fails; the report proposes removing the call
    none         the step fails as it would have (no answer)

    GET  /                the question
    GET  /shot.png        the page when the step stopped
    GET  /api/state       {"steps", "note", "answered"}: the steps recorded so far
    POST /api/answer      {"answer", "name", "optional", "text"}
    POST /api/event       an event the test's page sent (a beacon): kept for the listener

Its address is also written to <output dir>/selfheal/ask.json while it waits.

Every request is checked (localserver.py, SEC-94): the Host is this server's, an Origin is its own, an API
call carries the session's token (X-Selfheal-Token; the page reads it from the ?token= of the address
opened) and a POST is JSON. /api/event is the one way in for another origin - the test's page sends its
beacons there - and it needs its own token, in its address (beacon_url), since a beacon sets no header.

Usage:
    ask = Ask(question, shot); url = ask.start(port=0, open_browser=True)
    ask.answer() -> None until answered; ask.update(steps, note); ask.close()
"""

import html
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from selfheal import localserver

ANSWERS = ("steps", "described", "bug", "not_needed", "none")
MAX_TEXT = 2000


class Ask:
    def __init__(self, question, shot=None):
        self.question = question            # {"test", "keyword", "selector", "variable", "keywords", "expected", "now", "name"}
        self.shot = Path(shot) if shot else None
        self.lock = threading.Lock()
        self.steps, self.note, self.given, self.beacons, self.suggested = [], "", None, [], ""
        self.server = None
        self.token, self.event_token = localserver.new_token(), localserver.new_token()
        self.base_url = self.beacon_url = ""

    # -------------------------------------------------------- the listener's side

    def start(self, port=0, open_browser=True):
        """Serves the page; the address to open (it carries the session's token)."""

        self.server = ThreadingHTTPServer(("127.0.0.1", int(port or 0)), handler_for(self))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.beacon_url = f"{self.base_url}api/event?token={self.event_token}"
        url = f"{self.base_url}?token={self.token}"
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        return url

    def answer(self):
        """The answer given, or None; taken once (a "steps" answer that did not help asks again)."""

        with self.lock:
            given, self.given = self.given, None
            return given

    def update(self, steps, note=None, suggested=None):
        with self.lock:
            self.steps = steps
            if note is not None:
                self.note = note
            if suggested is not None:
                self.suggested = suggested

    def events(self):
        with self.lock:
            return list(self.beacons)

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    # -------------------------------------------------------- the page's side

    def state(self):
        with self.lock:
            return {"steps": self.steps, "note": self.note, "suggested": self.suggested,
                    "answered": self.given is not None}

    def give(self, body):
        answer = body.get("answer")
        if answer not in ANSWERS:
            return {"ok": False, "message": f"answer: one of {', '.join(ANSWERS)}"}
        name = " ".join(str(body.get("name") or "").split())
        if answer == "steps" and self.steps and not name:
            return {"ok": False, "message": "give the new steps a keyword name"}
        text = " ".join(str(body.get("text") or "").split())
        if answer == "described" and not text:
            return {"ok": False, "message": "write the missing step first"}
        if len(text) > MAX_TEXT:
            return {"ok": False, "message": f"keep the description under {MAX_TEXT} characters"}
        with self.lock:
            self.given = {"answer": answer, "name": name, "optional": bool(body.get("optional")), "text": text}
            self.note = "Claude is doing the steps you described..." if answer == "described" else \
                "Answer received: the test goes on."
        return {"ok": True, "message": self.note}

    def keep_event(self, body):
        if isinstance(body, dict):
            with self.lock:
                self.beacons.append(body)


def handler_for(ask):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def refuse(self, api, post, **beacon):
            why = localserver.refused(self, beacon.pop("token", ask.token), api, post, **beacon)
            if why:
                localserver.drain(self)
                self.send(403, json.dumps({"ok": False, "message": f"refused: {why}"}))
            return bool(why)

        def do_GET(self):
            path = self.path.split("?")[0]
            if self.refuse(path.startswith("/api/"), False):
                return
            if path == "/":
                return self.send(200, page(ask.question), "text/html; charset=utf-8")
            if path == "/shot.png" and ask.shot and ask.shot.is_file():
                return self.send(200, ask.shot.read_bytes(), "image/png")
            if path == "/api/state":
                return self.send(200, json.dumps(ask.state(), ensure_ascii=False))
            self.send(404, json.dumps({"ok": False}))

        def do_POST(self):
            if self.path.split("?")[0] == "/api/event":     # a beacon from the test's page: its own token
                if self.refuse(True, True, token=ask.event_token, foreign_origin_ok=True, token_in_query=True,
                               json_only=False):
                    return
            elif self.refuse(True, True):
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                return self.send(400, json.dumps({"ok": False, "message": "not JSON"}))
            if self.path == "/api/answer":
                return self.send(200, json.dumps(ask.give(body if isinstance(body, dict) else {})))
            if self.path.split("?")[0] == "/api/event":
                ask.keep_event(body)
                return self.send(204, b"")
            self.send(404, json.dumps({"ok": False}))

    return Handler


def page(question):
    data = json.dumps(question, ensure_ascii=False).replace("</", "<\\/")
    return PAGE.replace("__DATA__", data).replace("__TITLE__", html.escape("selfheal: a step needs you"))


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root { --bg:#f7f7f5; --card:#fff; --ink:#1d1d1b; --muted:#6b6b66; --line:#e3e2dc; --accent:#2f5bd3;
        --ok:#1f7a4d; --bad:#b3261e; --code:#f1f0ea; }
@media (prefers-color-scheme: dark) { :root { --bg:#151514; --card:#1f1f1d; --ink:#ecebe6; --muted:#a3a29b;
        --line:#34332f; --accent:#8aa8ff; --ok:#6fcf9b; --bad:#ff8a80; --code:#2a2a27; } }
* { box-sizing:border-box } body { margin:0; background:var(--bg); color:var(--ink);
  font:14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif }
main { max-width:960px; margin:0 auto; padding:24px 16px 64px }
h1 { font-size:21px; margin:0 0 4px } h2 { font-size:15px; margin:0 0 8px } .muted { color:var(--muted) }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; margin:12px 0 }
code { background:var(--code); border-radius:6px; padding:1px 5px; font:12.5px/1.45 ui-monospace, Consolas, monospace;
  word-break:break-all }
ol { margin:6px 0 0; padding-left:22px } li { margin:3px 0 }
input[type=text], textarea { font:inherit; width:100%; max-width:420px; padding:6px 8px; border-radius:8px;
  border:1px solid var(--line); background:var(--card); color:var(--ink) } textarea { max-width:100% }
button { font:inherit; border-radius:8px; border:1px solid var(--line); background:var(--card); color:var(--ink);
  padding:7px 12px; cursor:pointer } button.primary { background:var(--accent); color:#fff; border-color:var(--accent) }
button:disabled { opacity:.45; cursor:not-allowed } .actions { display:flex; gap:8px; flex-wrap:wrap; margin-top:12px }
img { max-width:100%; border:1px solid var(--line); border-radius:8px } .note { margin-top:10px; font-weight:600 }
.note.bad { color:var(--bad) } .note.ok { color:var(--ok) } label { display:block; margin-top:10px }
</style></head><body><main>
<h1>A step needs you</h1>
<div class="muted">The test is waiting. Its element is gone and selfheal found nothing like it.</div>
<div class="card" id="q"></div>
<div class="card">
  <h2>If the application's flow changed</h2>
  <p>Do the new steps in <b>the test's browser window</b> (not this page) until the step's element is on the page.
     Each click, typed value and choice is recorded below. Then press <b>Continue</b>.</p>
  <div id="steps" class="muted">Nothing recorded yet.</div>
  <label>Keyword name for the new steps<br><input type="text" id="name" placeholder="e.g. Accept The Terms"></label>
  <label><input type="checkbox" id="optional"> These steps may not always show (a popup, a notice): pass them by when
    they do not</label>
  <div class="actions"><button class="primary" id="continue">Continue</button></div>
</div>
<div class="card">
  <h2>Or describe the missing step</h2>
  <p>Write it in plain English, as you would tell a tester. Claude does it in the test's browser, finds each
     element's locator and the report proposes the code.</p>
  <textarea id="text" rows="3" placeholder="e.g. Type the product name in the search box and press Enter"></textarea>
  <div class="actions"><button class="primary" id="describe">Let Claude do it</button></div>
</div>
<div class="card">
  <h2>Otherwise</h2>
  <div class="actions">
    <button data-answer="bug">It is an application bug</button>
    <button data-answer="not_needed">This step is no longer needed</button>
    <button data-answer="none">Do not know: fail the step</button>
  </div>
</div>
<div class="note" id="note"></div>
<div class="card"><h2>The page when the test stopped</h2><img src="/shot.png" alt="The page when the test stopped"
  onerror="this.closest('.card').remove()"></div>
</main>
<script>
// The session token (SEC-94): in the address the server opened; every API call sends it.
const TOKEN = new URLSearchParams(location.search).get("token") || "";
const api = (path, opts = {}) => fetch(path, {...opts, headers: {...(opts.headers || {}), "X-Selfheal-Token": TOKEN}});
const Q = __DATA__;
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
let named = false, done = false;
document.getElementById("q").innerHTML = `<h2>${esc(Q.test)}</h2>
  <p><b>${esc(Q.keyword)}</b> <code>${esc(Q.selector)}</code>${Q.variable ? ` (${esc(Q.variable)})` : ""}</p>
  <p class="muted">${esc((Q.keywords || []).join(" > "))}</p>
  ${Q.expected ? `<p>It passed on <code>${esc(Q.expected)}</code></p>` : ""}
  <p>The browser is on <code>${esc(Q.now)}</code></p>
  ${Q.reason ? `<p class="muted">${esc(Q.reason)}</p>` : ""}`;
document.getElementById("name").addEventListener("input", () => { named = true; });
async function refresh() {
  if (done) return;
  try {
    const s = await (await api("/api/state")).json();
    document.getElementById("steps").innerHTML = s.steps.length
      ? `<ol>${s.steps.map(x => x.action === "tab" ? `<li>${x.to === "new" ? "then in the new tab it opened" : "back to the first tab"}</li>` : `<li>${esc(x.action)} <b>${esc(x.name || "")}</b> <code>${esc(x.selector)}</code>${
          x.secret ? " (a secret: never kept - its environment variable is used, flow.secret_env)" : x.value != null ? ` = <code>${esc(x.value)}</code>` : ""}</li>`).join("")}</ol>`
      : "Nothing recorded yet.";
    if (!named && s.suggested) document.getElementById("name").value = s.suggested;
    if (s.note) { const n = document.getElementById("note"); n.textContent = s.note; n.className = "note"; }
  } catch (e) { done = true; document.getElementById("note").textContent = "The test has gone on: this page can be closed."; }
}
async function answer(kind) {
  const body = {answer: kind, name: document.getElementById("name").value, optional: document.getElementById("optional").checked,
                text: document.getElementById("text").value};
  const r = await (await api("/api/answer", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})).json();
  const n = document.getElementById("note"); n.textContent = r.message; n.className = "note " + (r.ok ? "ok" : "bad");
}
document.getElementById("continue").addEventListener("click", () => answer("steps"));
document.getElementById("describe").addEventListener("click", () => answer("described"));
document.querySelectorAll("[data-answer]").forEach(b => b.addEventListener("click", () => answer(b.dataset.answer)));
setInterval(refresh, 700); refresh();
</script></body></html>
"""
