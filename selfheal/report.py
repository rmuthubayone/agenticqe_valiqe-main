"""
Report: the run's records as proposals a person accepts or rejects.

    <output dir>/selfheal/report.json     {"generated", "summary", "proposals", "records"}
    <output dir>/selfheal/report.html     the same, readable; its Accept / Reject / Undo
                                          buttons work when `selfheal review` serves it

A proposal per thing to change, not per failure: a locator healed in
ten tests is one proposal ("seen" 10). Its "action":

    locator     the healed (or, in report mode, suggested) selector for
                the locator's value - "editable" when the Robot editor
                found where it is written (editors.robot.locate); else
                "why" says what a person changes by hand
    flow        a flow change a person answered (flows.py): the new
                steps written as a keyword and its call (Robot) or as
                Playwright calls before the failing call (editors.code_flow),
                or the call removed (not needed) - "editable" when the
                failing call is still at its file and line; "code" is
                what Accept writes, "text" the person's words for a
                described step
    review      what a person does about the other kinds (advice);
                a step whose element was not found also has "describe":
                where a person's plain-words description of the missing
                step is kept (review's POST /api/describe, describe.py)

Usage:
    python -m selfheal report <output dir>
    from selfheal.report import write; write(output_dir)
"""

import html
import json
import os
import sys
import time
from pathlib import Path

from selfheal import classify as kinds
from selfheal.records import FOLDER, read_all, read_tests


REPORT_JSON = "report.json"
REPORT_HTML = "report.html"
REVIEW_CMD = "review.cmd"
DECISIONS = "decisions.json"        # what was decided about each proposal (review.py writes it)
ADVICE = {
    kinds.FLOW: "The element is gone and the page is not the one the step passed on. If the application's flow "
                "changed, describe the missing step below and Run and fix: the test runs again, the step is done "
                "on the live page, its locators found and the code shown here. Otherwise report it as a bug. "
                "Update the test case's steps if they describe the old flow.",
    kinds.BUG: "This looks like an application bug ({reason}). Report it; the script is not changed.",
    kinds.DATA: "The test data ({reason}). Give the test new data; the script is not changed.",
    kinds.CODE: "The script itself ({reason}). A developer fixes the code.",
    kinds.AUTH: "The sign-in ({reason}). Sign in again or renew the session the tests use (a stored session, a "
                "token, the test user's password); the script is not changed.",
    kinds.OVERLAY: "A popup covered the element ({reason}). If it shows on every run, close it in the test or set "
                   "up the session so it does not show (a cookie already accepted); add its close button's name "
                   "to overlays.words to let selfheal close it.",
    kinds.EXPECTED: "The checked value changed ({reason}). If the application changed it on purpose, update the "
                    "expected value in the test; otherwise report it as a bug.",
    kinds.CONTEXT: "The selector does not reach the element ({reason}). Write the step for the frame or tab it is "
                   "in (Playwright: frameLocator / the new page; Browser library: 'iframe >>> selector', "
                   "Switch Page).",
    kinds.ORDER: "The test depends on another ({reason}). Make it set up what it needs itself (its own data, its "
                 "own sign-in), or keep the order it passed in.",
    kinds.UNKNOWN: "Not classified. Look at the message and the screenshot.",
}


def retried(record, tests):
    """How a test that ran more than once ended (config retry, or the framework's retries); "" otherwise."""

    result = (tests or {}).get(record.get("test"))
    if not result or result["attempt"] <= 1 and not result["retry"]:
        return ""
    if result["retry"]:
        return " It was run again, and the run stopped before the next attempt."
    if result["failed"]:
        return f" It was run {result['attempt']} times and failed every time."
    return f" It was run again and passed on attempt {result['attempt']}: the failure was not the script's."


def advice(record, tests=None):
    kind = record.get("kind")
    if kind == kinds.INFRA or kind == kinds.WAIT and record.get("environment"):
        return (f"The environment failed ({record.get('reason')}). Check the site, the network or the test "
                "machine and run again." + retried(record, tests))
    if kind == kinds.WAIT:
        return ("The page was slow: the element appeared after a longer wait. If it repeats, raise this step's timeout."
                + retried(record, tests))
    if kind == kinds.LOCATOR:
        if record.get("limit"):
            return "The test reached its limit of heals: the page has changed a lot - review the test."
        return ("The selector matches no element and no similar element was found on the page. Fix the locator by "
                "hand (the page's scan is kept with the record) - or, if a step is missing before it, describe it "
                "below and Run and fix.")
    return ADVICE.get(kind, ADVICE[kinds.UNKNOWN]).format(reason=record.get("reason") or "")


def describable(record):
    """
    Where a person's description of the missing step is kept for this
    record, or None: a step whose element was not found and not healed
    (a flow change, or a locator with no element like it), its page known,
    and not answered as a bug or no longer needed.
    """

    from selfheal.flows import key_of

    flow = record.get("flow") or {}
    if record.get("kind") not in (kinds.FLOW, kinds.LOCATOR) or record.get("healed") or record.get("new"):
        return None
    if not record.get("old") or not (record.get("page") or {}).get("url") or flow.get("answer") in ("bug", "not_needed"):
        return None
    return {"key": key_of(record["old"], record["page"]["url"]), "test": record.get("test"),
            "source": record.get("source"), "line": record.get("line"), "page": record.get("page"),
            "text": flow.get("text") if flow.get("answer") == "described" else "", "error": flow.get("error"),
            "tried": flow.get("tried") or []}


def flows_for(config, record):
    from selfheal import flows
    return flows.for_library(config, record.get("library"))


def code_of(flow, target, config, robot=True):
    """What Accept writes for steps: the new keyword and the call put before the failing call (Robot), or the
    Playwright calls put before it (inline: TypeScript, JavaScript, Python); None otherwise."""

    from selfheal import flows

    if flow.get("answer") != "steps" or not flow.get("steps") or not target or "error" in target:
        return None
    after = (flow.get("reorder") or {}).get("after")
    if after:                               # the steps are the test's own next calls: the failing call moves
        try:
            text = Path(target["file"]).read_text(encoding="utf-8").splitlines()[int(after) - 1].strip()
        except (OSError, UnicodeDecodeError, IndexError, ValueError):
            text = ""
        return {"move": True, "call": target["call"], "after": text, "after_line": int(after),
                "file": target.get("file"), "line": target.get("line")}
    if not robot and target.get("bdd"):
        from selfheal.editors import bdd_flow
        return {"bdd": True, "feature": target["feature"], "feature_line": target["feature_line"],
                "step": bdd_flow.feature_line(flow, target), "before": target["step_text"],
                "definition": "\n".join(bdd_flow.definition_text(flow, target, config)).strip(),
                "file": target.get("file")}
    if not robot:
        from selfheal.editors import code_flow
        return {"inline": True, "keyword": "\n".join(code_flow.code_text(flow, target, config)),
                "call": f"{target['indent']}{target['call']}", "file": target.get("file"), "line": target.get("line")}
    name = flow.get("name") or flows.suggested_name(flow["steps"])
    return {"keyword": flows.keyword_text(name, flow["steps"], flow.get("optional"), config,
                                          documentation=flows.documentation_of(flow)),
            "call": f"    {name}\n    {target['call']}    ...", "file": target.get("file"), "line": target.get("line")}


def settings_or_defaults(config):
    from selfheal import config as settings

    if config:
        return config
    try:
        return settings.load()
    except Exception:
        return settings.merge(settings.DEFAULTS, {})


def proposals_of(records, config=None, tests=None):
    """The records grouped into proposals (see the module docstring)."""

    from selfheal import editors

    config = settings_or_defaults(config)
    found = {}
    for record in records:
        flow = record.get("flow") or {}
        robot = editors.adapter_of(record) == editors.ROBOT
        if flow.get("answer") in ("steps", "not_needed") and (flow.get("steps") or flow["answer"] == "not_needed"):
            if robot:
                from selfheal.editors import robot as robot_editor
                target = robot_editor.flow_target(flow)
            else:
                from selfheal.editors import bdd_flow, code_flow
                # A BDD suite: a Gherkin step and its definition (flow.bdd "step"), else calls in the definition.
                target = bdd_flow.bdd_target(flow, config) if flow.get("gherkin") else {"error": ""}
                if "error" in target:
                    target = code_flow.flow_target(flow, config)
            key = ("flow", flow.get("source"), flow.get("line"), flow["answer"], flow.get("name"))
            proposal = found.setdefault(key, {
                "id": record["id"], "action": "flow", "kind": record["kind"], "kind_name": record["kind_name"],
                "answer": {**{k: flow.get(k) for k in ("answer", "steps", "name", "optional", "source", "line",
                                                       "key", "text", "described", "gherkin", "reorder")},
                           "root": record.get("root")},
                "editable": "error" not in target,
                "target": target if "error" not in target else None,
                "why": target.get("error"),
                "code": code_of(flow, target, flows_for(config, record), robot),
                "library": record.get("library"),
                "adapter": editors.adapter_of(record),
                "suite_source": record.get("suite_source"), "records": [], "tests": [],
            })
        elif record.get("kind") == kinds.LOCATOR and record.get("new"):
            target = editors.locate(record, config)
            where = (target.get("file"), target.get("line"), target.get("name")) if "error" not in target else \
                (record.get("source"), record.get("line"), record.get("raw"))
            key = ("locator",) + where + (record["new"],)
            frame = record.get("frame") or ""
            # Written without its frame (frameLocator(...).locator("#card")): the new value is written so too.
            write = record["new"][len(frame):] if frame and "error" not in target and record["new"].startswith(frame) \
                and target.get("value") != record.get("old") else None
            proposal = found.setdefault(key, {
                "id": record["id"], "action": "locator", "kind": record["kind"], "kind_name": record["kind_name"],
                "old": record.get("old"), "new": record["new"], "write": write, "variable": record.get("variable"),
                "call": call_change(target, write or record["new"]),
                "editable": "error" not in target, "target": target if "error" not in target else None,
                "why": target.get("error"), "healed": record.get("healed"), "by": (record.get("decision") or {})
                .get("by"), "suite_source": record.get("suite_source"), "adapter": editors.adapter_of(record),
                "root": record.get("root"), "records": [], "tests": [],
            })
        else:
            key = ("review", record.get("kind"), record.get("source"), record.get("line"), record.get("test"),
                   record.get("step"))
            proposal = found.setdefault(key, {
                "id": record["id"], "action": "review", "kind": record.get("kind"),
                "kind_name": record.get("kind_name"), "advice": advice(record, tests), "describe": describable(record),
                "records": [], "tests": [],
            })
        proposal["records"].append(record["id"])
        if record.get("test") not in proposal["tests"]:
            proposal["tests"].append(record.get("test"))
    for proposal in found.values():
        proposal["seen"] = len(proposal["records"])
    return list(found.values())


def summary_of(records):
    """Counts: records, heals, kinds, tests; which layer found each healed or suggested element (by_layer); each
    model layer's calls and tokens (layers)."""

    counts, by_layer, layers = {}, {}, {}
    for record in records:
        counts[record.get("kind_name") or "unknown"] = counts.get(record.get("kind_name") or "unknown", 0) + 1
        decision = record.get("decision") or {}
        if record.get("new") and decision.get("by"):
            by_layer[decision["by"]] = by_layer.get(decision["by"], 0) + 1
        for usage in decision.get("usage") or []:
            layer = layers.setdefault(usage.get("provider") or "?", {"calls": 0, "tokens": 0})
            layer["calls"] += 1
            layer["tokens"] += int(usage.get("prompt_tokens") or 0) + int(usage.get("output_tokens") or 0)
    return {"records": len(records), "healed": sum(1 for r in records if r.get("healed")), "kinds": counts,
            "tests": len({r.get("test") for r in records}), "by_layer": by_layer, "layers": layers}


def build(output_dir, config=None):
    records = read_all(output_dir)
    for record in records:
        if record.get("shot"):
            record["shot_path"] = str(Path(record.pop("_folder")) / record["shot"])
        else:
            record.pop("_folder", None)
    config = settings_or_defaults(config)
    tests = read_tests(output_dir)
    proposals = proposals_of(records, config, tests)
    confirmed(proposals, output_dir, records, tests, config)
    decided(proposals, Path(output_dir) / FOLDER)
    summary = summary_of(records)
    summary["passed_on_retry"] = sum(1 for result in tests.values() if result["attempt"] > 1 and not result["failed"])
    summary["auto_accepted"] = sum(1 for p in proposals if (p.get("decision") or {}).get("auto")
                                   and p["decision"].get("decision") == "accepted" and not p["decision"].get("same_as"))
    return {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"), "output_dir": str(Path(output_dir).resolve()),
            "summary": summary, "proposals": proposals, "records": records,
            "accept": {"auto": bool(config["accept"]["auto"])},
            "review": review_command(output_dir, records)}


def call_change(target, new):
    """A locator built in the code (editors.code_locator), a Selenium By pair (editors.selenium_locator): {"old",
    "new"} code Accept swaps; None otherwise."""

    if (target or {}).get("kind") == "by":
        from selfheal.editors import selenium_locator
        return {"old": target["text"], "new": selenium_locator.code_for(new, target)}
    if (target or {}).get("kind") != "call":
        return None
    from selfheal.editors import code_locator
    return {"old": target["text"], "new": code_locator.call_for(new, target)}


def confirmed(proposals, output_dir, records, tests, config):
    """
    Each healed locator's history across runs (history.py): this run's
    heals recorded (passed: every test that used it passed), and on each
    proposal "confirmed": {"runs", "passed", "failed"} - this run included.
    """

    from selfheal.history import HealHistory, run_id

    history = HealHistory(config["state_dir"])
    heals = {}
    for proposal in proposals:
        if proposal["action"] != "locator" or not proposal.get("healed"):
            continue
        results = [tests.get(name) for name in proposal["tests"]]
        passed = None if not results or any(r is None for r in results) else not any(r["failed"] for r in results)
        heals[(proposal["old"], proposal["new"])] = passed
    try:
        history.record(run_id(output_dir, records), heals)
    except OSError:                     # a history that cannot be written: the report still is
        pass
    for proposal in proposals:
        if proposal["action"] == "locator" and proposal.get("new"):
            proposal["confirmed"] = history.of(proposal["old"], proposal["new"])


def decided(proposals, folder):
    """
    Each proposal's decision so far (review's decisions.json: accepted - by
    a person or by the run itself, config accept.auto - rejected, undone,
    or left for a person with the reason), so the report shows it. An
    accepted change stays one that can be undone: its value is no longer
    where the run found it, which is not a reason for "no Accept".
    """

    try:
        decisions = json.loads((folder / DECISIONS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    accepted = {}
    for proposal in proposals:
        decision = decisions.get(proposal["id"])
        if decision:
            proposal["decision"] = decision
            if decision.get("decision") == "accepted" and proposal["action"] == "locator":
                accepted[(proposal.get("old"), proposal.get("new"))] = proposal["id"]
    for proposal in proposals:
        decision = proposal.get("decision") or {}
        same = accepted.get((proposal.get("old"), proposal.get("new"))) if proposal["action"] == "locator" else None
        if not decision and same and not proposal.get("editable"):
            # The same change seen from another place of the script: it was made by the accepted one.
            proposal["decision"] = decision = {**decisions[same], "same_as": same}
        if decision.get("decision") == "accepted":
            proposal["editable"], proposal["why"] = True, None
            if decision.get("file") and not proposal.get("target"):
                proposal["target"] = {"file": decision["file"], "line": decision.get("line")}


# ── The command that serves this report (its Accept / Reject / Undo) ─────────────────────────────────────────────────

def review_command(output_dir, records):
    """The run's python, the folder the run started in (its selfheal.json) and this output folder: the command for
    PowerShell and for cmd, and the review.cmd file that runs it on a double-click."""

    root = next((r["root"] for r in records if r.get("root")), None) or os.getcwd()
    python, out = sys.executable, str(Path(output_dir).resolve())
    config = Path(root) / "selfheal.json"
    extra = f' --config "{config}"' if config.is_file() else ""
    return {
        "root": root, "python": python, "output_dir": out,
        "powershell": f"Set-Location '{root}'; & '{python}' -m selfheal review '{out}'"
                      + (f" --config '{config}'" if config.is_file() else ""),
        "cmd": f'cd /d "{root}" && "{python}" -m selfheal review "{out}"{extra}',
        "file": str(Path(out) / FOLDER / REVIEW_CMD),
    }


def write_review_cmd(folder, review):
    text = ("@echo off\r\nrem Opens this report with its Accept / Reject / Undo buttons working. Close this window to stop.\r\n"
            f"cd /d \"{review['root']}\"\r\n\"{review['python']}\" -m selfheal review \"{review['output_dir']}\""
            + (f" --config \"{Path(review['root']) / 'selfheal.json'}\"" if "--config" in review["cmd"] else "")
            + "\r\nif errorlevel 1 pause\r\n")
    (folder / REVIEW_CMD).write_bytes(text.encode("utf-8"))           # its \r\n as written


def write(output_dir, config=None):
    """Writes report.json and report.html; returns the HTML file. config: the run's settings (flow.keywords for
    the code shown), else selfheal.json here or the defaults."""

    report = build(output_dir, config)
    folder = Path(output_dir) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    for record in report["records"]:
        if record.get("shot_path"):
            try:
                record["shot_url"] = Path(record["shot_path"]).resolve().relative_to(folder.resolve()).as_posix()
            except ValueError:
                record["shot_url"] = Path(record["shot_path"]).resolve().as_uri()
    (folder / REPORT_JSON).write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    page = folder / REPORT_HTML
    page.write_text(render(report), encoding="utf-8")
    if os.name == "nt":
        write_review_cmd(folder, report["review"])
    return page


def render(report):
    data = json.dumps(report, ensure_ascii=False).replace("</", "<\\/")
    return PAGE.replace("__DATA__", data).replace("__TITLE__", html.escape(f"Selfheal report {report['generated']}"))


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root { --bg:#f7f7f5; --card:#fff; --ink:#1d1d1b; --muted:#6b6b66; --line:#e3e2dc; --accent:#2f5bd3;
        --ok:#1f7a4d; --warn:#9a6200; --bad:#b3261e; --code:#f1f0ea; }
@media (prefers-color-scheme: dark) { :root { --bg:#151514; --card:#1f1f1d; --ink:#ecebe6; --muted:#a3a29b;
        --line:#34332f; --accent:#8aa8ff; --ok:#6fcf9b; --warn:#e6b155; --bad:#ff8a80; --code:#2a2a27; } }
* { box-sizing:border-box } body { margin:0; background:var(--bg); color:var(--ink);
  font:14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif }
main { max-width:1100px; margin:0 auto; padding:24px 16px 64px }
h1 { font-size:22px; margin:0 0 4px } .muted { color:var(--muted) }
.tiles { display:flex; flex-wrap:wrap; gap:12px; margin:16px 0 24px }
.tile { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:10px 14px; min-width:120px }
.tile b { display:block; font-size:20px }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; margin:12px 0 }
.head { display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between }
.badge { font-size:12px; padding:2px 8px; border-radius:99px; border:1px solid var(--line) }
.k1b,.k1c,.k1h { color:var(--ok) } .k1a,.k1f,.k1g,.k1i,.k1j,.k1k,.kunknown { color:var(--warn) }
.k1d,.k1e,.k5 { color:var(--bad) }
code, pre { background:var(--code); border-radius:6px; font:12.5px/1.45 ui-monospace, Consolas, monospace }
code { padding:1px 5px } pre { padding:10px; overflow:auto; white-space:pre-wrap; word-break:break-word }
.diff .del { color:var(--bad) } .diff .add { color:var(--ok) }
button { font:inherit; border-radius:8px; border:1px solid var(--line); background:var(--card); color:var(--ink);
  padding:6px 12px; cursor:pointer } button.primary { background:var(--accent); color:#fff; border-color:var(--accent) }
button:disabled { opacity:.45; cursor:not-allowed } .actions { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px }
details { margin-top:8px } summary { cursor:pointer; color:var(--muted) }
img.shot { max-width:100%; border:1px solid var(--line); border-radius:8px; margin-top:8px }
.status { margin-top:8px } .status.ok { color:var(--ok) } .status.bad { color:var(--bad) }
.note { background:var(--card); border:1px dashed var(--line); border-radius:10px; padding:10px 14px }
.note p { margin:0 0 8px } .cmd { display:grid; grid-template-columns:auto 1fr auto; gap:8px; align-items:center; margin-top:6px }
.cmd pre { margin:0; min-width:0 } @media (max-width:640px) { .cmd { grid-template-columns:1fr } }
.describe { margin-top:10px; padding-top:10px; border-top:1px solid var(--line) } .describe p { margin:4px 0 8px }
textarea { font:inherit; width:100%; padding:6px 8px; border-radius:8px; border:1px solid var(--line);
  background:var(--card); color:var(--ink) }
.fixrun { margin-top:10px } pre.console { max-height:260px; overflow:auto; white-space:pre-wrap; margin:6px 0 0 }
.spin { display:inline-block; width:12px; height:12px; border:2px solid var(--line); border-top-color:var(--accent);
  border-radius:50%; animation:spin 1s linear infinite; vertical-align:-1px } @keyframes spin { to { transform:rotate(360deg) } }
</style></head><body><main>
<h1>Selfheal report</h1>
<div class="muted" id="sub"></div>
<div class="tiles" id="tiles"></div>
<div class="note" id="mode"></div>
<div id="list"></div>
</main>
<script>
// The session token (SEC-94): in the address the server opened; every API call sends it.
const TOKEN = new URLSearchParams(location.search).get("token") || "";
const api = (path, opts = {}) => fetch(path, {...opts, headers: {...(opts.headers || {}), "X-Selfheal-Token": TOKEN}});
const DATA = __DATA__;
const byId = Object.fromEntries(DATA.records.map(r => [r.id, r]));
let served = false;
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const LAYER = {code: "code", ollama: "local model", claude: "Claude prompt", claude_mcp: "Claude MCP",
               anthropic: "Claude API prompt", anthropic_tools: "Claude API tools", fallback: "the framework's own fallback"};
const layer = k => LAYER[k] || k;
function tiles() {
  const s = DATA.summary, t = [["Records", s.records], ["Healed", s.healed], ["Tests", s.tests]]
    .concat(s.auto_accepted ? [["Accepted automatically", s.auto_accepted]] : [])
    .concat(s.passed_on_retry ? [["Passed on a retry", s.passed_on_retry]] : [])
    .concat(Object.entries(s.kinds))
    .concat(Object.entries(s.by_layer || {}).map(([k, v]) => [`Found by ${layer(k)}`, v]))
    .concat(Object.entries(s.layers || {}).map(([k, v]) => [`${layer(k)}: ${v.calls} call(s)`, `${v.tokens} tokens`]));
  document.getElementById("tiles").innerHTML = t.map(([k, v]) => `<div class="tile"><b>${esc(v)}</b>${esc(k)}</div>`).join("");
  document.getElementById("sub").textContent = `Generated ${DATA.generated} - ${DATA.output_dir}`;
}
function diffHtml(text) {
  return text.split("\n").map(l => `<span class="${l.startsWith("+") && !l.startsWith("+++") ? "add" :
    l.startsWith("-") && !l.startsWith("---") ? "del" : ""}">${esc(l)}</span>`).join("\n");
}
function describeBox(p) {
  const d = p.describe;
  if (!d) return "";
  return `<div class="describe"><b>Describe the missing step</b>
    <p class="muted">In plain English, as you would tell a tester: what to do on the page before this step.
      <b>Run and fix</b> runs this test again now; when it reaches this step, Claude does what you wrote on the live
      page (through selfheal's tools), selfheal finds each element's locator, and the code is shown here to Accept.</p>
    <textarea data-text="${p.id}" rows="3" placeholder="e.g. Type the product name in the search box and press Enter">${esc(d.text)}</textarea>
    ${d.error ? `<p class="muted">Last try: ${esc(d.error)}${(d.tried || []).length ? ` - it did: ${esc(d.tried.map(t => `${t.action} ${t.name || t.selector}`).join(", "))}` : ""}</p>` : ""}
    <div class="actions"><button class="primary" data-fix="${p.id}">Run and fix</button></div>
    <div class="fixrun" id="f-${p.id}" hidden></div></div>`;
}
const stepList = steps => `<ol>${steps.map(x => `<li>${esc(x.action)} <b>${esc(x.name || "")}</b> <code>${esc(x.selector)}</code>${
  x.secret ? " (a secret: from its environment variable, flow.secret_env)" : x.value != null ? ` = <code>${esc(x.value)}</code>` : ""}</li>`).join("")}</ol>`;
const clock = s => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
async function runAndFix(id, button) {
  const status = document.getElementById("s-" + id), box = document.getElementById("f-" + id);
  const text = document.querySelector(`[data-text="${id}"]`).value;
  status.className = "status"; status.textContent = "Starting the test...";
  let j;
  try {
    j = await (await api("/api/fix", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id, text})})).json();
  } catch (e) { status.className = "status bad"; status.textContent = String(e); return; }
  status.className = "status " + (j.ok ? "" : "bad"); status.textContent = j.message || "";
  if (!j.ok) return;
  button.disabled = true; box.hidden = false;
  const poll = async () => {
    let s;
    try { s = await (await api(`/api/fix/${j.job}`)).json(); } catch (e) { setTimeout(poll, 3000); return; }
    if (s.status === "running") {
      box.innerHTML = `<p><span class="spin"></span> Running <b>${esc(s.test)}</b> - ${clock(s.seconds)}. The test's browser
        may open; Claude does the described step when the test reaches it.</p>
        <details open><summary>Console</summary><pre class="console">${esc(s.console.join("\n"))}</pre></details>`;
      const con = box.querySelector(".console"); con.scrollTop = con.scrollHeight;
      setTimeout(poll, 1500);
      return;
    }
    button.disabled = false;
    showFix(id, j.job, s);
  };
  poll();
}
function showFix(id, job, s) {
  const status = document.getElementById("s-" + id), box = document.getElementById("f-" + id), r = s.result || {};
  const test = r.passed === true ? "The test passed" : r.passed === false ? `The test failed${r.message ? `: ${r.message}` : ""}` : "The test did not run";
  const log = r.log ? ` <a href="${esc(r.log)}" target="_blank">Log</a>` : "";
  if (r.fixed) {
    status.className = "status ok"; status.textContent = `Fixed in ${clock(s.seconds)}. ${test}.`;
    box.innerHTML = `<p>Claude did ${r.steps.length} step(s); selfheal found each element's locator.${log}</p>${stepList(r.steps)}
      ${r.code ? `<p class="muted">The code: the keyword, at the end of ${esc(r.code.file)}</p><pre>${esc(r.code.keyword)}</pre>
      <p class="muted">and its call, before the failing call (line ${esc(r.code.line)})</p><pre>${esc(r.code.call)}</pre>` : ""}
      ${r.editable ? `<div class="actions"><button class="primary" data-fixact="accept">Accept</button>
        <button data-fixact="undo" disabled>Undo</button></div>` : `<p class="muted">No Accept: ${esc(r.why || "")}</p>`}
      <div class="status" data-fixstatus></div>`;
    box.querySelectorAll("[data-fixact]").forEach(b => b.addEventListener("click", async () => {
      const out = box.querySelector("[data-fixstatus]");
      out.className = "status"; out.textContent = "Working...";
      try {
        const a = await (await api(`/api/fix/${job}/${b.dataset.fixact}`, {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"})).json();
        out.className = "status " + (a.ok ? "ok" : "bad");
        out.innerHTML = esc(a.message || "") + (a.diff ? `<pre class="diff">${diffHtml(a.diff)}</pre>` : "");
        const accepted = b.dataset.fixact === "accept" && a.ok;
        box.querySelector('[data-fixact="accept"]').disabled = accepted;
        box.querySelector('[data-fixact="undo"]').disabled = !accepted;
      } catch (e) { out.className = "status bad"; out.textContent = String(e); }
    }));
  } else {
    status.className = "status bad"; status.textContent = `Not fixed: ${r.error || "no reason given"}. ${test}.`;
    box.innerHTML = `${(r.steps || []).length ? `<p>What Claude did before it stopped:</p>${stepList(r.steps)}` : ""}
      <p class="muted">Write the step differently (what to click or type, in order) and Run and fix again.${log}</p>
      <details><summary>Console</summary><pre class="console">${esc((s.console || []).join("\n"))}</pre></details>`;
  }
}
function card(p) {
  const first = byId[p.records[0]] || {};
  const where = p.target ? `${p.target.file}:${p.target.line}` : `${first.source || "?"}:${first.line || "?"}`;
  const code = p.code && p.code.move ? `<p class="muted">Accept moves the failing call in ${esc(p.code.file)} from line ${esc(p.code.line)} to after line ${esc(p.code.after_line)}</p>
       <pre>${esc(p.code.after)}\n${esc(p.code.call)}</pre>`
    : p.code && p.code.bdd ? `<p class="muted">Accept writes a Gherkin step in ${esc(p.code.feature)}, before line ${esc(p.code.feature_line)}</p>
       <pre>${esc(p.code.step)}\n${esc(p.code.before)}</pre><p class="muted">and its definition at the end of ${esc(p.code.file)}</p>
       <pre>${esc(p.code.definition)}</pre>`
    : p.code && p.code.inline ? `<p class="muted">The code Accept writes in ${esc(p.code.file)}, before the failing call (line ${esc(p.code.line)})</p>
       <pre>${esc(p.code.keyword)}\n${esc(p.code.call)}</pre>`
    : p.code ? `<p class="muted">The code Accept writes: the keyword, at the end of ${esc(p.code.file)}</p>
       <pre>${esc(p.code.keyword)}</pre><p class="muted">and its call, before the failing call (line ${esc(p.code.line)})</p>
       <pre>${esc(p.code.call)}</pre>` : "";
  const steps = p.action === "flow" && p.answer.answer === "steps"
    ? `${p.answer.text ? `<p>You described: <i>${esc(p.answer.text)}</i></p>
       <p>Claude did ${p.answer.steps.length} step(s) on the live page; selfheal found each element's locator.</p>`
       : `<p>A person showed ${p.answer.steps.length} new step(s)${p.answer.optional ? " (may not always show)" : ""}.</p>`}
       <p>${p.code && p.code.move ? "They are the test's own next calls: Accept moves" : p.code && p.code.bdd ? "Accept writes them as a Gherkin step and its definition" : p.code && p.code.inline ? "Accept writes them as Playwright calls" : `Accept writes them as the keyword <b>${esc(p.answer.name)}</b> and calls it`}${p.code && p.code.move ? "" : " before"} <code>${esc(p.target ? p.target.call : "?")}</code>${p.code && p.code.move ? " after them" : ""}
       at ${esc(where)}.</p><ol>${p.answer.steps.map(x => x.action === "tab" ? `<li>${x.to === "new" ? "then in the new tab it opened" : "back to the first tab"}</li>` : `<li>${esc(x.action)} <b>${esc(x.name || "")}</b> <code>${esc(x.selector)}</code>${
         x.secret ? " (a secret: from its environment variable, flow.secret_env)" : x.value != null ? ` = <code>${esc(x.value)}</code>` : ""}</li>`).join("")}</ol>${code}
       ${p.editable ? "" : `<p class="muted">No Accept: ${esc(p.why)}</p>`}`
    : p.action === "flow"
    ? `<p>A person said this step is no longer needed. Accept removes the call <code>${esc(p.target ? p.target.call : "?")}</code>
       at ${esc(where)}.</p>${p.editable ? "" : `<p class="muted">No Accept: ${esc(p.why)}</p>`}`
    : "";
  const runs = p.confirmed && p.confirmed.runs > 1 ? `<p class="muted">Healed the same way in ${esc(p.confirmed.runs)} runs:
       the tests passed in ${esc(p.confirmed.passed)}${p.confirmed.failed ? `, failed in ${esc(p.confirmed.failed)}` : ""}.</p>` : "";
  const stale = p.by === "fallback" ? `<p>The primary selector is stale and the fallback written with it worked:
       Accept puts the fallback in the primary's place (or remove the primary by hand).</p>` : "";
  const change = p.action === "flow" ? steps : p.action === "locator"
    ? `${stale}${runs}<p>${p.healed ? "Healed" : "Suggested"} by <b>${esc(layer(p.by))}</b>: <code>${esc(p.old)}</code> &rarr; <code>${esc(p.new)}</code>
       ${p.variable ? ` in <code>${esc(p.variable)}</code>` : ""}</p><p class="muted">Written at ${esc(where)}</p>
       ${p.call ? `<p>A locator built in the code: Accept replaces <code>${esc(p.call.old)}</code> with <code>${esc(p.call.new)}</code>.</p>` : ""}
       ${p.editable ? "" : `<p class="muted">No Accept: ${esc(p.why)}</p>`}`
    : `<p>${esc(p.advice)}</p>${describeBox(p)}`;
  const d = first.decision || {};
  const evidence = first.decision ? `<details><summary>How it was found</summary><pre>${esc(JSON.stringify(
      {asked: d.asked, reason: d.reason, rejected: (d.rejected || []).length ? d.rejected : undefined,
       candidates: d.candidates, usage: (d.usage || []).length ? d.usage : undefined}, null, 1))}</pre></details>` : "";
  const trail = (d.trail || []).length ? `<details><summary>Claude MCP's lookups (${d.trail.length})</summary><ol>${
      d.trail.map(x => `<li><b>${esc(x.tool)}</b> <code>${esc(JSON.stringify(x.args))}</code><br><span class="muted">${
        esc(x.result)}</span></li>`).join("")}</ol></details>` : "";
  const message = first.message ? `<details><summary>Message</summary><pre>${esc(first.message)}</pre></details>` : "";
  const facts = first.facts ? `<details><summary>What the page told</summary><pre>${esc(JSON.stringify(first.facts, null, 1))}</pre></details>` : "";
  const shot = first.shot_url ? `<details><summary>Screenshot</summary><img class="shot" src="${esc(first.shot_url)}" alt="The page when the step ran"></details>` : "";
  // What was decided so far: by a person, or by the run itself (config accept.auto).
  const dec = p.decision || {}, accepted = dec.decision === "accepted" && !dec.same_as;
  const decided = dec.same_as ? ["ok", "Changed by the accepted change of this locator (see its card)."]
    : accepted ? ["ok", `${dec.auto ? "Accepted automatically" : "Accepted"}: ${dec.where || "the script"} changed. Undo puts it back.`]
    : dec.decision === "patch" ? ["ok", `Patch written for ${dec.where || "the script"}; nothing was changed. Apply it yourself: ${(dec.patches || []).join(", ")}`]
    : dec.decision === "rejected" ? ["", "Rejected: nothing changed."]
    : dec.decision === "undone" ? ["", "Undone: the file is as it was."]
    : dec.decision === "left" ? ["", `Not accepted automatically: ${dec.why}`] : ["", ""];
  const buttons = (p.action === "locator" || p.action === "flow") && p.editable && !dec.same_as
    ? `<div class="actions"><button class="primary" data-act="accept" data-id="${p.id}"${accepted ? " disabled" : ""}>Accept</button>
       <button data-act="reject" data-id="${p.id}"${accepted ? " disabled" : ""}>Reject</button><button data-act="undo" data-id="${p.id}"${accepted ? "" : " disabled"}>Undo</button></div>` : "";
  return `<div class="card" id="p-${p.id}"><div class="head"><div><span class="badge k${esc(p.kind)}">${esc(p.kind)} ${esc(p.kind_name)}</span>
    <b> ${esc(first.keyword || "test")}</b> <span class="muted">${esc((first.keywords || []).join(" > "))}</span></div>
    <span class="muted">${esc(p.seen)} time(s): ${esc(p.tests.join(", "))}</span></div>
    ${change}${buttons}<div class="status ${decided[0]}" id="s-${p.id}">${esc(decided[1])}</div>${evidence}${trail}${message}${facts}${shot}</div>`;
}
async function act(kind, id) {
  const status = document.getElementById("s-" + id);
  status.className = "status"; status.textContent = "Working...";
  try {
    const r = await api(`/api/${kind}`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id})});
    const j = await r.json();
    status.className = "status " + (j.ok ? "ok" : "bad");
    status.innerHTML = esc(j.message || "") + (j.diff ? `<pre class="diff">${diffHtml(j.diff)}</pre>` : "")
      + (j.dryrun ? `<details><summary>Dry run</summary><pre>${esc(j.dryrun)}</pre></details>` : "");
    const card = document.getElementById("p-" + id);
    if (j.ok) {
      card.querySelector('[data-act="accept"]').disabled = kind === "accept";
      card.querySelector('[data-act="reject"]').disabled = kind === "accept";
      card.querySelector('[data-act="undo"]').disabled = kind !== "accept";
    }
  } catch (e) { status.className = "status bad"; status.textContent = String(e); }
}
async function start() {
  tiles();
  document.getElementById("list").innerHTML = DATA.proposals.length ? DATA.proposals.map(card).join("")
    : `<div class="card">Nothing failed or healed in this run.</div>`;
  try { served = location.protocol.startsWith("http") && (await api("/api/ping")).ok; } catch (e) { served = false; }
  const rv = DATA.review || {};
  const line = (label, text) => text ? `<div class="cmd"><span class="muted">${esc(label)}</span><pre>${esc(text)}</pre>
    <button data-copy="${esc(text)}">Copy</button></div>` : "";
  const auto = (DATA.accept || {}).auto
    ? "<p><b>Accept without a person is on</b> (accept.auto): the run accepted the heals its settings allow; each card says what was done, and Undo puts a change back.</p>" : "";
  document.getElementById("mode").innerHTML = auto + (served
    ? "Accept changes the script: a locator's value, or the steps a person showed or described (a backup is kept; the suite is dry-run checked). Run and fix runs a test again now, does the missing step you described and shows its code."
    : `<p><b>This page is opened from disk, so Accept and Reject are off</b> (a browser does not let a page change files).
       To use them, open the report through selfheal: double-click <code>${esc(rv.file || "review.cmd")}</code>, or run one of these.
       The report opens again with its buttons working; keep that window open while you review.</p>
       ${line("PowerShell", rv.powershell)}${line("Command Prompt", rv.cmd)}`);
  document.querySelectorAll("button[data-copy]").forEach(b => b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = "Copied"; }
    catch (e) { const r = document.createRange(); r.selectNodeContents(b.previousElementSibling);
      getSelection().removeAllRanges(); getSelection().addRange(r); b.textContent = "Selected: Ctrl+C"; }
  }));
  document.querySelectorAll("button[data-act], button[data-fix]").forEach(b => {
    if (!served) b.title = "Open the report through selfheal (see above) to use this";
    if (!served) b.disabled = true;
    b.addEventListener("click", () => b.dataset.fix ? runAndFix(b.dataset.fix, b) : act(b.dataset.act, b.dataset.id));
  });
}
start();
</script></body></html>
"""
