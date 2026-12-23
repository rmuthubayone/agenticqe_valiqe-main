"""
Verify crawler: the deterministic checks of the crawler and its output, run
after a change to the crawler, before reviewing anything by hand. No model.

Checks (each one "pass", "fail" or "skipped", with details):
    tests        unittest discover -s agent/tests
    protected    the rules files, this verifier, the page scanner and the
                 real-scan fixtures unchanged since the base ref (committed
                 and working tree)
    hardcoded    no app-specific values (app names, domains from the crawl
                 configs) in agent/src/crawler.py
    output       a crawl output folder: files present (crawl_report.json,
                 coverage.json), scans in recorder format (the states' and
                 the after-action scans), transitions point at known states,
                 no denied or external action performed, no state outside
                 allowed_domains, text-pass entries marked as no state,
                 pages crawled signed in name their session file, the page
                 type names (page_types.json) given once, status counts;
                 with --credentials, no credential value in any output file
    determinism  two output folders give the same state ids per page

Writes the summary as JSON (stdout and --report). Exit code 0 when no check
failed, 1 otherwise.

Usage:
    python agent\\src\\verify_crawler.py [--base crawler-base]
        [--out agent\\output\\crawl\\run1] [--compare <other run folder>]
        [--config agent\\crawl_configs\\ariat.json] [--report <file.json>]
        [--credentials <the config's credentials file>]
"""

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

import state_home

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
CRAWLER = ROOT / "agent" / "src" / "crawler.py"
TESTS = ROOT / "agent" / "tests"
CONFIGS = state_home.crawl_configs(ROOT / "agent" / "crawl_configs")   # DEC-41: the installation home

PROTECTED = (
    "AGENTS.md", "agent/CRAWLER_TASK.md", "agent/src/verify_crawler.py",
    "agent/src/page_scanner.py", "agent/src/scan_page/",
    "agent/tests/fixtures/real_scans/",
)

SCAN_KEYS = {"version", "tool", "meta", "elements"}
# Transitions whose from / to states must be states of the page.
STATE_STATUSES = ("ok", "no_change", "restyled")
# Credential values shorter than this are not looked for (too common).
MIN_SECRET_LENGTH = 4
STATE_KEYS = {"state_id", "n", "url", "scan"}
TRANSITION_KEYS = {"id", "from_state", "to_state", "action", "status"}

# Generic words that may appear in a config domain but say nothing app-specific.
GENERIC_WORDS = {"www", "com", "net", "org", "development", "dev", "test", "staging", "uat", "app", "localhost"}


def result(status, **details):
    return {"status": status, **details}


def git(*args):
    run = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return run.stdout.strip() if run.returncode == 0 else None


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return e


# ============================================================
# Checks
# ============================================================

def check_tests():
    if not TESTS.exists():
        return result("skipped", reason="agent/tests does not exist yet")

    run = subprocess.run(
        [str(PYTHON), "-m", "unittest", "discover", "-s", str(TESTS), "-t", str(ROOT)],
        cwd=ROOT, capture_output=True, text=True, timeout=1800,
    )
    output = run.stderr + run.stdout
    ran = re.search(r"Ran (\d+) tests?", output)
    tail = output.strip().splitlines()[-25:]

    return result(
        "pass" if run.returncode == 0 and ran and int(ran.group(1)) > 0 else "fail",
        ran=int(ran.group(1)) if ran else 0,
        summary=tail[-1] if tail else "",
        failures=[line for line in tail if line.startswith(("FAIL:", "ERROR:"))],
        tail=tail if run.returncode else [],
    )


def check_protected(base):
    if git("rev-parse", "--verify", "--quiet", base) is None:
        return result("skipped", reason=f"base ref {base} not found")

    changed = set((git("diff", "--name-only", base) or "").splitlines())
    changed |= set((git("diff", "--name-only", "--cached", base) or "").splitlines())
    touched = sorted(
        path for path in changed
        if any(path == p or (p.endswith("/") and path.startswith(p)) for p in PROTECTED)
    )
    return result("fail" if touched else "pass", changed=touched)


def app_terms():
    terms = set()
    for config_file in CONFIGS.glob("*.json"):
        config = read_json(config_file)
        if not isinstance(config, dict):
            continue
        if isinstance(config.get("app"), str):
            terms.add(config["app"].lower())
        urls = [config.get("start_url")] + list(config.get("allowed_domains") or [])
        for url in filter(None, urls):
            host = urlparse(url if "//" in url else "//" + url).hostname or ""
            terms |= {w for w in host.lower().split(".") if len(w) > 2 and w not in GENERIC_WORDS}
    return sorted(terms)


def check_hardcoded():
    if not CRAWLER.exists():
        return result("skipped", reason="agent/src/crawler.py does not exist yet")

    terms = app_terms()
    if not terms:
        return result("skipped", reason="no crawl configs to take app terms from")

    hits = []
    for number, line in enumerate(CRAWLER.read_text(encoding="utf-8").splitlines(), 1):
        for term in terms:
            if term in line.lower():
                hits.append(f"{number}: {line.strip()[:120]}")
    return result("fail" if hits else "pass", terms=terms, hits=hits[:20])


def page_dirs(out):
    return sorted({p.parent for p in Path(out).rglob("states.json")})


def check_page(folder, config, root):
    problems = []
    states = read_json(folder / "states.json")
    transitions = read_json(folder / "transitions.json")
    if isinstance(states, Exception) or isinstance(transitions, Exception):
        return {"page": folder.relative_to(root).as_posix(), "problems": ["states.json or transitions.json unreadable"]}, [], Counter()

    ids = set()
    for state in states:
        missing = STATE_KEYS - set(state)
        if missing:
            problems.append(f"state {state.get('n')}: missing {sorted(missing)}")
            continue
        ids.add(state["state_id"])
        scan = read_json(folder / state["scan"])
        if isinstance(scan, Exception) or not SCAN_KEYS <= set(scan):
            problems.append(f"state {state['n']}: scan missing or not recorder format")
        elif not scan["elements"]:
            problems.append(f"state {state['n']}: scan has no elements")
        else:
            unmarked = [e.get("key") for e in scan["elements"]
                        if (e.get("element") or {}).get("textPass") and not (e.get("element") or {}).get("ignoredInState")]
            if unmarked:
                problems.append(f"state {state['n']}: text-pass entries not marked as no state: {unmarked[:3]}")
        host = urlparse(state["url"]).hostname or ""
        allowed = (config or {}).get("allowed_domains") or []
        if allowed and not any(host == d or host.endswith("." + d) for d in allowed):
            problems.append(f"state {state['n']}: outside allowed domains ({host})")

    deny = [d.lower() for d in (config or {}).get("deny_actions") or []]
    statuses = Counter()
    for t in transitions:
        missing = TRANSITION_KEYS - set(t)
        if missing:
            problems.append(f"transition {t.get('id')}: missing {sorted(missing)}")
            continue
        statuses[t["status"]] += 1
        if t["status"] in STATE_STATUSES:
            for side in ("from_state", "to_state"):
                if t[side] not in ids:
                    problems.append(f"transition {t['id']}: unknown {side} {t[side]}")
            action_text = json.dumps(t.get("action") or {}).lower()
            if any(d in action_text for d in deny):
                problems.append(f"transition {t['id']}: denied action was performed")
        if t.get("scan"):
            kept = read_json(folder / t["scan"])
            if isinstance(kept, Exception) or not SCAN_KEYS <= set(kept):
                problems.append(f"transition {t['id']}: its scan {t['scan']} missing or not recorder format")

    report = read_json(folder / "crawl_report.json")
    if isinstance(report, Exception):
        problems.append("crawl_report.json missing or unreadable")
    elif report.get("identity") and not report.get("session_file"):
        problems.append(f"crawled as identity {report['identity']!r} but the report names no session_file")

    failed = [f"{t.get('id')}: {t.get('reason')}" for t in transitions if t.get("status") == "failed"]
    page = {
        "page": folder.relative_to(root).as_posix() or folder.name,
        "states": len(states), "transitions": len(transitions), "statuses": dict(statuses),
        "screenshots": len(list((folder / "screenshots").glob("*.jpg"))) if (folder / "screenshots").exists() else 0,
        "failed_examples": failed[:5], "problems": problems[:20],
    }
    return page, [s["state_id"] for s in states if "state_id" in s], statuses


def output_problems(out, secrets):
    """Problems of the output folder as a whole: coverage, page type names, credential values written."""

    problems = []
    if not (Path(out) / "coverage.json").exists() and not any(Path(out).glob("*/coverage.json")):
        problems.append("coverage.json missing")
    names_file = Path(out) / "page_types.json"
    if names_file.exists():
        names = read_json(names_file)
        if isinstance(names, Exception) or not isinstance(names, dict):
            problems.append("page_types.json unreadable")
        else:
            empty = [k for k, v in names.items() if not (v or {}).get("name")]
            if empty:
                problems.append(f"page_types.json: types without a name: {empty[:5]}")
    values = [v for v in secrets if len(v) >= MIN_SECRET_LENGTH]
    if values:
        for path in Path(out).rglob("*"):
            if path.is_file() and path.suffix in (".json", ".html", ".log"):
                text = path.read_text(encoding="utf-8", errors="ignore")
                if any(value in text for value in values):
                    problems.append(f"{path.relative_to(out).as_posix()}: holds a credential value")
                    if len(problems) > 20:
                        break
    return problems


def secret_values(path):
    """The string values of a credentials file (nested objects included)."""

    data = read_json(path) if path else None
    values = []

    def walk(item):
        if isinstance(item, dict):
            for key, value in item.items():
                if not str(key).startswith("//"):
                    walk(value)
        elif item is not None and not isinstance(item, (list, bool)):
            values.append(str(item))

    if isinstance(data, dict):
        walk(data)
    return values


def check_output(out, config, secrets=()):
    if not out:
        return result("skipped", reason="no --out folder given"), {}
    if not Path(out).exists():
        return result("fail", reason=f"{out} does not exist"), {}

    folders = page_dirs(out)
    if not folders:
        return result("fail", reason="no states.json found"), {}

    pages, sequences, totals = [], {}, Counter()
    for folder in folders:
        page, sequence, statuses = check_page(folder, config, Path(out))
        pages.append(page)
        sequences[page["page"]] = sequence
        totals += statuses

    bad = [p for p in pages if p["problems"]]
    whole = output_problems(out, secrets)
    site = read_json(Path(out) / "site.json")
    return result(
        "fail" if bad or whole else "pass",
        output_problems=whole,
        pages=len(pages), states=sum(p["states"] for p in pages),
        transitions=sum(p["transitions"] for p in pages), statuses=dict(totals),
        site_pages=len(site) if isinstance(site, list) else None,
        page_details=pages,
    ), sequences


def check_determinism(sequences, other, config):
    if not other:
        return result("skipped", reason="no --compare folder given")

    _, other_sequences = check_output(other, config)
    differ = sorted(
        page for page in set(sequences) | set(other_sequences)
        if sequences.get(page) != other_sequences.get(page)
    )
    return result("fail" if differ else "pass", pages_compared=len(sequences), differ=differ)


# ============================================================
# Main
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="Deterministic checks of the crawler and its output.")
    parser.add_argument("--base", default="crawler-base", help="git ref the protected files are compared with")
    parser.add_argument("--out", help="crawl output folder to check")
    parser.add_argument("--compare", help="second output folder of the same config (determinism)")
    parser.add_argument("--config", help="crawl config used (deny list, allowed domains)")
    parser.add_argument("--report", help="also write the summary to this file")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--credentials", help="the crawl's credentials file: no value of it may be in the output")
    args = parser.parse_args()

    config = read_json(args.config) if args.config else None
    config = config if isinstance(config, dict) else None

    output, sequences = check_output(args.out, config, secret_values(args.credentials))
    checks = {
        "tests": result("skipped", reason="--skip-tests") if args.skip_tests else check_tests(),
        "protected": check_protected(args.base),
        "hardcoded": check_hardcoded(),
        "output": output,
        "determinism": check_determinism(sequences, args.compare, config),
    }
    summary = {
        "verdict": "fail" if any(c["status"] == "fail" for c in checks.values()) else "pass",
        "head": git("log", "--oneline", "-1"),
        "checks": checks,
    }

    text = json.dumps(summary, indent=2)
    print(text)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(text, encoding="utf-8")

    sys.exit(0 if summary["verdict"] == "pass" else 1)


if __name__ == "__main__":
    main()
