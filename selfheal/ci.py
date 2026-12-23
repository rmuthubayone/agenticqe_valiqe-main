"""
CI: a run's heals reviewed by a team, away from the machine that ran the
tests (SH-15).

    summary     the run as Markdown: what was healed (with how many runs
                healed it the same way - history.py), what was accepted,
                and each failure's kind and advice. Written to a file, to
                GitHub Actions' step summary ($GITHUB_STEP_SUMMARY) or to an
                Azure Pipelines build summary (##vso[task.uploadsummary]).
    junit       a JUnit XML file: one test case per test selfheal touched,
                each heal or failure kind a <property> - for a CI's test
                report tab.
    pull        the heals accepted on a new git branch, committed, pushed
                and a pull request opened with the summary as its text
                (gh), so the change is reviewed like any other.

    python -m selfheal summary <output> [--out summary.md] [--step-summary] [--junit selfheal-junit.xml]
    python -m selfheal pull-request <output> [--accept auto|all] [--branch ...] [--base main] [--no-push] [--dry-run]

pull-request needs a clean working copy (nothing staged or changed in
tracked files): the branch holds selfheal's changes only. --accept auto
takes the proposals the accept settings allow (as accept.auto would, on
or off); all takes every change that can be written. The working copy
is left on the branch it was on.
"""

import os
import subprocess
import time
from pathlib import Path
from xml.sax.saxutils import quoteattr

from selfheal import report as reports


# ============================================================
# Markdown
# ============================================================

def cell(text, limit=120):
    text = " ".join(str(text or "").split()).replace("|", "\\|")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def code(text, limit=80):
    text = cell(text, limit).replace("`", "'")
    return f"`{text}`" if text else ""


def summary_markdown(data):
    """The report (report.build's) as Markdown."""

    summary = data["summary"]
    proposals = data["proposals"]
    lines = [f"## selfheal: {summary['healed']} healed, {summary['records']} record(s) in {summary['tests']} test(s)", ""]
    kinds = summary.get("kinds") or {}
    if kinds:
        lines += ["Failure kinds: " + ", ".join(f"{name} {count}" for name, count in sorted(kinds.items())), ""]
    if summary.get("auto_accepted"):
        lines += [f"Accepted automatically: {summary['auto_accepted']}", ""]
    if summary.get("passed_on_retry"):
        lines += [f"Passed on a retry: {summary['passed_on_retry']}", ""]

    changes = [p for p in proposals if p["action"] in ("locator", "flow")]
    if changes:
        lines += ["### Changes to review", "", "| Change | Found by | Tests | Runs healed the same way | Status |",
                  "|---|---|---|---|---|"]
        for p in changes:
            decision = p.get("decision") or {}
            status = ("accepted automatically" if decision.get("auto") and decision.get("decision") == "accepted"
                      else decision.get("decision") or ("can be accepted" if p.get("editable") else
                                                        f"by hand: {cell(p.get('why'), 60)}"))
            if p["action"] == "locator":
                change = f"{code(p.get('old'))} → {code(p.get('new'))}"
                runs = p.get("confirmed") or {}
                history = f"{runs['runs']} (passed {runs.get('passed', 0)})" if runs.get("runs") else ""
                found_by = p.get("by") or ""
            else:
                answer = p.get("answer") or {}
                change = (f"remove {code((p.get('target') or {}).get('call'))}" if answer.get("answer") == "not_needed"
                          else f"{len(answer.get('steps') or [])} new step(s): {cell(answer.get('text') or answer.get('name'), 60)}")
                history, found_by = "", "a person"
            lines.append(f"| {change} | {cell(found_by)} | {cell(', '.join(p.get('tests') or []), 80)} | {history} "
                         f"| {cell(status, 60)} |")
        lines.append("")

    reviews = [p for p in proposals if p["action"] == "review"]
    if reviews:
        lines += ["### Failures", "", "| Kind | Tests | What to do |", "|---|---|---|"]
        for p in reviews:
            lines.append(f"| {cell(p.get('kind'))} {cell(p.get('kind_name'))} | {cell(', '.join(p.get('tests') or []), 80)} "
                         f"| {cell(p.get('advice'), 200)} |")
        lines.append("")
    if not changes and not reviews:
        lines += ["Nothing to heal or review.", ""]
    lines.append(f"Report: `{data.get('output_dir')}/selfheal/report.html` "
                 f"(`python -m selfheal review {data.get('output_dir')}` for Accept, Reject and Undo)")
    return "\n".join(lines) + "\n"


# ============================================================
# JUnit
# ============================================================

def junit_xml(data):
    """A JUnit XML file: a test case per test selfheal touched, each record a property."""

    by_test = {}
    for record in data["records"]:
        test = record.get("test") or "(no test)"
        by_test.setdefault(test, {"suite": record.get("suite") or "selfheal", "records": []})["records"].append(record)
    cases = []
    for test, found in by_test.items():
        props = []
        for record in found["records"]:
            what = f"{record.get('kind')} {record.get('kind_name')}: {record.get('reason')}"
            if record.get("healed") or record.get("new"):
                what += f" ({record.get('old')} -> {record.get('new')})"
            props.append(f'      <property name="selfheal" value={quoteattr(cell(what, 500))}/>')
        cases.append(f'  <testcase classname={quoteattr(str(found["suite"]))} name={quoteattr(test)} time="0">\n'
                     f'    <properties>\n' + "\n".join(props) + "\n    </properties>\n  </testcase>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<testsuite name="selfheal" tests="{len(cases)}" failures="0" errors="0" skipped="0" '
            f'timestamp={quoteattr(data.get("generated") or "")}>\n' + "\n".join(cases) + "\n</testsuite>\n")


def summary(output_dir, config=None, out=None, step_summary=False, junit=None):
    """The report built (and written), its Markdown returned; written where asked. Returns (markdown, [where])."""

    reports.write(output_dir, config)
    data = reports.build(output_dir, config)
    text = summary_markdown(data)
    written = []
    if out:
        Path(out).write_text(text, encoding="utf-8")
        written.append(str(out))
    if step_summary:
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
                handle.write(text + "\n")
            written.append("GitHub step summary")
        elif os.environ.get("TF_BUILD"):            # Azure Pipelines: a summary file uploaded to the build
            path = Path(out or Path(output_dir) / reports.FOLDER / "summary.md").resolve()
            if not out:
                path.write_text(text, encoding="utf-8")
            print(f"##vso[task.uploadsummary]{path}")
            written.append("Azure Pipelines build summary")
    if junit:
        Path(junit).write_text(junit_xml(data), encoding="utf-8")
        written.append(str(junit))
    return text, written


# ============================================================
# A pull request
# ============================================================

class GitError(RuntimeError):
    pass


def git(root, *args, check=True):
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    if check and done.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {(done.stderr or done.stdout).strip()}")
    return done.stdout.strip()


def accept_all(review, mode):
    """The changes accepted: auto - those the accept settings allow; all - every one that can be written."""

    if mode == "auto":
        return review.auto_accept()["accepted"]
    accepted = []
    decided = review.decisions()
    for proposal in review.report["proposals"]:
        if proposal["action"] not in ("locator", "flow") or not proposal.get("editable"):
            continue
        if (decided.get(proposal["id"]) or {}).get("decision") in ("accepted", "rejected", "patch"):
            continue
        result = review.accept(proposal["id"])
        if result["ok"]:
            accepted.append({"id": proposal["id"], "message": result["message"], "file": result.get("file"),
                             "files": result.get("files"),
                             "old": proposal.get("old"), "new": proposal.get("new")})
    return accepted


def pull_request(output_dir, config, root=".", mode="auto", branch=None, base=None, push=True, open_pr=True,
                 dry_run=False, title=None):
    """
    The run's heals on a new branch, committed, pushed and a pull request
    opened (see the module docstring). Returns {"ok", "branch", "files",
    "accepted", "pr", "message"}. Raises GitError.
    """

    from selfheal.review import Review

    root = Path(git(root, "rev-parse", "--show-toplevel"))
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise GitError("the working copy has changes: commit or stash them first, so the branch holds selfheal's only")
    before = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    base = base or before
    branch = branch or f"selfheal/heals-{time.strftime('%Y%m%d-%H%M%S')}"
    review = Review(output_dir, config)
    if dry_run:
        can = [p for p in review.report["proposals"] if p["action"] in ("locator", "flow") and p.get("editable")]
        return {"ok": True, "branch": branch, "files": [], "accepted": [], "pr": None,
                "message": f"would accept up to {len(can)} change(s) ({mode}) on {branch}, from {base}"}
    git(root, "switch", "-c", branch)
    try:
        review.write_override = True            # its own new branch: the change is the pull request
        accepted = accept_all(review, mode)
        files = sorted({str(Path(f).resolve()) for a in accepted for f in (a.get("files") or [a.get("file")]) if f})
        if not files:
            git(root, "switch", before)
            git(root, "branch", "-D", branch)
            return {"ok": True, "branch": None, "files": [], "accepted": [], "pr": None,
                    "message": "nothing to accept: no branch made"}
        git(root, "add", "--", *files)
        text = summary_markdown(reports.build(output_dir, config))
        title = title or f"selfheal: {len(accepted)} healed locator(s) and flow step(s)"
        git(root, "commit", "-m", title, "-m", "\n".join(f"- {a['message']}" for a in accepted))
    except Exception:
        git(root, "switch", "-f", before, check=False)
        git(root, "branch", "-D", branch, check=False)
        raise
    pr = None
    try:
        if push:
            git(root, "push", "-u", "origin", branch)
            if open_pr:
                body = Path(output_dir) / reports.FOLDER / "pull-request.md"
                body.write_text(text, encoding="utf-8")
                done = subprocess.run(["gh", "pr", "create", "--base", base, "--head", branch, "--title", title,
                                       "--body-file", str(body)], cwd=root, capture_output=True, text=True,
                                      encoding="utf-8", errors="replace")
                if done.returncode != 0:
                    raise GitError(f"gh pr create: {(done.stderr or done.stdout).strip()}")
                pr = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else None
    finally:
        git(root, "switch", before)             # the working copy as it was; the changes are on the branch
    return {"ok": True, "branch": branch, "files": files, "accepted": accepted, "pr": pr,
            "message": f"{len(accepted)} change(s) committed on {branch}" + (f": {pr}" if pr else "")}
