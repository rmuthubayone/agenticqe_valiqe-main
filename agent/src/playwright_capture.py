"""
Run capture for a Playwright test: the Playwright form of run_capture.py (the Robot listener), same result.

A discovery run of a test written as Playwright TypeScript runs the spec itself: each step of it runs inside
step() (script_support/ts/capture.ts), and the first step that fails - or, when the body passed, the page it
ended on - has its live page scanned in the browser the test used. The scripts that scan are the crawler's
(page_scanner / crawler), the ones run_capture.py gives the Robot run; the spec only runs them. This module is
the two halves around that run:

    prepare(folder, config)   before the run: scripts.json (the scan, text pass and popup scripts) in the folder
                              the run is given (QE_CAPTURE_DIR)
    finish(folder)            after it: the raw reads of capture.ts made what run_capture.py writes -
                              scan.json (the crawler's format, plain texts added), screenshot.png, capture.json
                              {"url", "keyword", "call", "message", "at", "covered"?, "at_end"?} - and the raw
                              files removed

Nothing in the files is Robot's or Playwright's: the orchestrator's discovery rounds read the folder as before.

Usage (the Playwright runner, playwright_runner.py, calls them):
    playwright_capture.prepare(folder, config)      # config: {"popup_words", "deny_actions", "text_pass"}
    ... run the spec with QE_CAPTURE_DIR=<folder> ...
    playwright_capture.finish(folder)
"""

import json
from pathlib import Path

from crawler import _POPUP_SCRIPT, _TEXT_PASS_SCRIPT, _popup_words, add_text_entries, text_pass_options
import secret_values
from run_capture import CAPTURE_FILE, CONTROLS_SCRIPT, MAX_CONTROLS, SCAN_FILE, WORDS_FILE, scan_script

SCRIPTS_FILE = "scripts.json"
RAW_SCAN = "scan.raw.json"
RAW_TEXT = "text.raw.json"


# ============================================================
# Before the run
# ============================================================

def prepare(folder, config=None):
    """The folder the run captures into: emptied, with the scripts capture.ts runs in the page."""

    folder = Path(folder)
    for old in (CAPTURE_FILE, SCAN_FILE, RAW_SCAN, RAW_TEXT, "screenshot.png"):
        (folder / old).unlink(missing_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    config = config or {}
    text_config = config.get("text_pass") or {}
    (folder / WORDS_FILE).write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    scripts = {
        "scan": scan_script(),
        "popup": _POPUP_SCRIPT.strip(),
        "popup_args": {"words": _popup_words(config)},
        "controls": CONTROLS_SCRIPT,
    }
    if text_config.get("text_pass", True) is not False:
        scripts["text_pass"] = _TEXT_PASS_SCRIPT
        scripts["text_pass_args"] = [{"app": "app", "page": None, "build": "run"}, text_pass_options(text_config)]
    (folder / SCRIPTS_FILE).write_text(json.dumps(scripts, ensure_ascii=False), encoding="utf-8")


# ============================================================
# After the run
# ============================================================

def covering(raw):
    """The popup in front as run_capture.covering gives it: {"popup", "control", "consent", "controls"}, or an error."""

    if raw.get("error"):
        return {"popup": None, "control": None, "controls": [], "error": raw["error"]}
    found, named = raw.get("found") or {}, raw.get("named") or {}
    if not found.get("token"):
        return {"popup": None, "control": None, "controls": [],
                "error": f"no popup in front{': an overlay' if found.get('overlay') else ''}"}
    control = named.get("control") if found.get("control") else None
    return {"popup": found.get("popup"), "control": control, "consent": bool(found.get("consent")),
            "controls": (named.get("controls") or [])[:MAX_CONTROLS]}


def finish(folder):
    """
    The capture of the run, in the format run_capture.py writes; the record ({} when the run captured nothing:
    every step passed in a run that did not end on a page, or the test never started).
    """

    folder = Path(folder)
    path = folder / CAPTURE_FILE
    if not path.exists():
        return {}
    record = json.loads(path.read_text(encoding="utf-8"))
    raw = folder / RAW_SCAN
    try:
        if raw.exists():
            scan = json.loads(raw.read_text(encoding="utf-8"))
            text = folder / RAW_TEXT
            if text.exists() and scan.get("elements"):
                try:
                    scan = add_text_entries(scan, json.loads(text.read_text(encoding="utf-8")),
                                            text_pass_options(_words_config(folder).get("text_pass") or {}))
                except (ValueError, TypeError):      # the scan is what counts
                    pass
            # Password fields blanked and the application's known secrets hidden, as a crawl writes a scan.
            scan = secret_values.clean_scan(scan, _words_config(folder))
            (folder / SCAN_FILE).write_text(json.dumps(scan, ensure_ascii=False), encoding="utf-8")
        elif "error" not in record:
            record["error"] = "the page was not scanned"
    except (OSError, ValueError) as error:
        record["error"] = f"{type(error).__name__}: {str(error)[:300]}"
    if isinstance(record.get("covered"), dict) and ("found" in record["covered"] or "error" in record["covered"]):
        record["covered"] = covering(record["covered"])
    for name in (RAW_SCAN, RAW_TEXT):
        (folder / name).unlink(missing_ok=True)
    record = secret_values.redact(record)
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def _words_config(folder):
    """The application's crawl config written before the run (WORDS_FILE), {} without it."""

    try:
        return json.loads((Path(folder) / WORDS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
