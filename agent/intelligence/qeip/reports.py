"""
Reports: one self-contained HTML report per application and environment (live execution of the last days, failure
causes and test stability), that can be downloaded or written on a schedule. It holds figures and evidence only; it
states no release verdict.

Reports: data/exports/release-<app>-<env>-<time>.html (the file name keeps its old prefix, so the reports written
earlier stay listed) and the same printed to .pdf by headless Chromium (exports retention); a schedule of kind
"report" writes both. The days of execution are the setting "release.report_days".

Usage:
    r = Reports(paths, settings, store, app_data, flakiness, telemetry)
    r.write_report("web_store", "default")
    r.write_report("web_store", "qa", later=tasks_submit)     # the HTML now, its PDF printed in the background
"""

import html
import time

from qeip.projects import BY_PROJECT, AppRecords


class Reports:
    def __init__(self, paths, settings, store, app_data, flakiness, telemetry):
        self.paths, self.settings, self.store = paths, settings, store
        self.app_data, self.flakiness, self.telemetry = app_data, flakiness, telemetry
        self.report_records = AppRecords(paths.exports)     # reports: exports/by_project/<project>/

    # ============================================================
    # Report
    # ============================================================

    def report_html(self, app, env="default", days=None):
        days = days or self.settings.get("release.report_days")
        names = self.app_data.tests_by_app().get(app, [])
        tests = len(set(names) | {r["test"] for r in self.flakiness.history.runs(mode="live", app=app)})
        t = self.telemetry.trends(app=app, days=days, mode="live")
        f = self.flakiness.report(app)
        e = html.escape
        tt = t["totals"]
        day_rows = "".join(f"<tr><td>{d['day']}</td><td>{d['jobs']}</td><td>{d['tests']}</td><td>{d['passed']}</td>"
                           f"<td>{'' if d['pass_rate'] is None else d['pass_rate']}%</td><td>{'' if d['step_pass_rate'] is None else d['step_pass_rate']}</td>"
                           f"<td>{'' if d['avg_test_s'] is None else d['avg_test_s']}</td></tr>" for d in t["days_rows"])
        test_rows = "".join(f"<tr><td>{e(r['test'])}</td><td>{e(r['state'])}{' (quarantined)' if r['quarantine'] else ''}</td>"
                            f"<td>{r['runs']}</td><td>{r['passes']}</td><td>{r['fails']}</td><td>{'' if r['score'] is None else r['score']}</td>"
                            f"<td>{e(r['pattern'] or '')}</td></tr>" for r in f["tests"])
        causes = "".join(f"<tr><td>{e(c['key'])}</td><td>{c['failures']}</td><td>{c.get('not_ran', 0)}</td><td>{e(', '.join(c['tests']))}</td></tr>" for c in t["causes"])
        stamp = time.strftime("%Y-%m-%d %H:%M")
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Report: {e(app)} ({e(env)})</title><style>
body{{font:14px/1.45 system-ui,Segoe UI,sans-serif;color:#1f2328;background:#fff;margin:24px auto;max-width:1000px;padding:0 16px}}
h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:16px;margin:28px 0 8px}}.muted{{color:#656d76}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #d0d7de;padding:6px 8px;text-align:left;vertical-align:top}}
th{{font-size:12px;color:#656d76}}
.kpis{{display:flex;gap:24px;flex-wrap:wrap;margin:12px 0}}.kpis b{{display:block;font-size:20px}}
</style></head><body>
<h1>Report: {e(app)} · {e(env)}</h1><p class="muted">{stamp} · BayOne VALIQE · {tests} test(s)</p>
<h2>Execution, last {days} day(s) (live runs)</h2>
<div class="kpis"><div><b>{tt['jobs']}</b>runs</div><div><b>{tt['tests']}</b>test runs</div><div><b>{'—' if tt['pass_rate'] is None else str(tt['pass_rate']) + '%'}</b>tests passed</div>
<div><b>{'—' if tt['step_pass_rate'] is None else str(tt['step_pass_rate']) + '%'}</b>steps passed</div><div><b>{'—' if tt['avg_test_s'] is None else str(tt['avg_test_s']) + ' s'}</b>average test time</div></div>
{('<table><tr><th>Day</th><th>Runs</th><th>Tests run</th><th>Passed</th><th>Test pass rate</th><th>Step pass rate %</th><th>Average test s</th></tr>' + day_rows + '</table>') if day_rows else '<p class="muted">No live runs in this period.</p>'}
{('<h2>Failure causes</h2><table><tr><th>Cause</th><th>Failed steps</th><th>Not built</th><th>Tests</th></tr>' + causes + '</table>') if causes else ''}
<h2>Test stability (since each test's last build)</h2>
{('<table><tr><th>Test</th><th>State</th><th>Runs</th><th>Passed</th><th>Failed</th><th>Flakiness %</th><th>Pattern</th></tr>' + test_rows + '</table>') if test_rows else '<p class="muted">No tests.</p>'}
<p class="muted" style="margin-top:28px">Every value comes from the platform's ledger: runs and their step outcomes and the flakiness checks. The number of days is a platform setting (Reports).</p>
</body></html>"""

    def write_report(self, app, env="default", actor="local", later=None):
        """The report's HTML file (written now). Its PDF is printed now, or - later given - handed to later(work)
        to print in the background (a request never waits on a browser, ARC-08); work() returns {"file": pdf}."""
        text = self.report_html(app, env)
        folder = self.report_records.folder("", app)          # the request's project's reports (SEC-42)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"release-{app}-{env}-{time.strftime('%Y%m%d-%H%M%S')}.html"
        path.write_text(text, encoding="utf-8")
        work = lambda: self._print_report(path, app, env, actor)        # noqa: E731
        if later is None:
            try:
                work()
            except RuntimeError:           # no PDF: the HTML report stands on its own (the event says why)
                pass
        else:
            later(work)
        return path

    def _print_report(self, path, app, env, actor):
        pdf, pdf_error = self.write_pdf(path)
        self.store.audit("report_written", self.paths.rel(path), after={"app": app, "env": env, "pdf": bool(pdf)}, actor=actor)
        self.store.event("report_written", f"Report: {app} ({env})" + ("" if pdf else f" (no PDF: {pdf_error})"),
                         app=app, severity="info" if pdf else "warn",
                         ref={"file": self.paths.rel(path), "pdf": self.paths.rel(pdf) if pdf else None})
        if pdf is None:
            raise RuntimeError(f"the HTML report was written; its PDF was not: {pdf_error}")
        return {"file": pdf}

    @staticmethod
    def write_pdf(html_path):
        """The report printed to PDF next to it by headless Chromium: (path, None) or (None, why)."""
        pdf = html_path.with_suffix(".pdf")
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    page = browser.new_page()
                    page.goto(html_path.resolve().as_uri(), wait_until="load")
                    page.pdf(path=str(pdf), format="A4", print_background=True,
                             margin={"top": "12mm", "bottom": "12mm", "left": "10mm", "right": "10mm"})
                finally:
                    browser.close()
            return pdf, None
        except Exception as exc:     # the HTML report stands on its own
            return None, str(exc).splitlines()[0][:200]

    def _older_report_app(self, name):
        """The request's project's application an older report (in exports/ itself, filed by the application's
        name alone) is of, when that project owns the application's older records; else None."""
        if self.report_records.project() is None:
            return name
        for app in sorted(self.app_data.apps.names(), key=len, reverse=True):
            if name.startswith(f"release-{app}-") and self.report_records.older_is_mine(app):
                return app
        return None

    def reports(self, app=None):
        """The request's project's written reports, newest first; app: that application's only
        (release-<app>-<env>-<time>). Its own folder's, and the older ones of its applications (SEC-42, SEC-46)."""
        pattern = f"release-{app}-*.html" if app else "release-*.html"
        own = self.report_records.folder("", app)
        files = list(own.glob(pattern)) if own.is_dir() else []
        if own != self.paths.exports and self.paths.exports.is_dir():
            files += [f for f in self.paths.exports.glob(pattern) if self._older_report_app(f.name)]
        files = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)
        return [{"name": p.name, "at": p.stat().st_mtime, "size": p.stat().st_size,
                 "pdf": p.with_suffix(".pdf").name if p.with_suffix(".pdf").exists() else None} for p in files[:100]]

    def report_path(self, name):
        """The request's project's report file of this name: (path, None), else (None, "other") when it is
        another project's, else (None, None)."""
        own = self.report_records.folder("", None) / name
        if own.is_file():
            return own, None
        older = self.paths.exports / name
        if older.is_file() and self._older_report_app(name.rsplit(".", 1)[0] + ".html"):
            return older, None
        elsewhere = older.is_file() or any(self.paths.exports.glob(f"{BY_PROJECT}/*/{name}"))
        return None, "other" if elsewhere else None
