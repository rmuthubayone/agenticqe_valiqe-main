"""SEC-81: a source check on the screens' JavaScript. A template literal written into innerHTML / outerHTML or
passed to insertAdjacentHTML may interpolate ${...} only through esc(...), unless the spot is in SAFE with a reason."""
import re
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parents[1] / "ui" / "js"
SINK = re.compile(r"(?:\.(?:inner|outer)HTML\s*\+?=|insertAdjacentHTML\s*\(\s*[^,]+,)\s*(?=`)")

# Interpolations reviewed on 26 Nov 2026 as safe. File name -> expressions, allowed in that file only.
# The check looks at plain reads (name, a.b, a[0]) inside HTML templates, including templates nested in other
# expressions; calls and ternaries are not judged themselves.
HTML_PARTS = {
 "app.js": [
  "back",
  "lines"
 ],
 "forms.js": [
  "blank",
  "odd",              # SET-C: an <option> built from esc(v)
  "dis",
  "i",
  "type"
 ],
 "ui.js": [
  "html"
 ],
 "admin.js": [
  "head"
 ],
 "appmap.js": [
  "c",
  "cards",
  "l",
  "pager",
  "v"
 ],
 "build.js": [
  "body",
  "head"
 ],
 "caseform.js": [
  "i"
 ],
 "caseupload.js": [
  "sheets"
 ],
 "command.js": [
  "k",
  "l",
  "s",
  "v"
 ],
 "completeness.js": [
  "head",
  "pager"
 ],
 "concrete.js": [
  "ask",
  "back",
  "head",
  "job",
  "left",
  "usage.html"
 ],
 "costs.js": [
  "d",
  "l"
 ],
 "discovery.js": [
  "back",
  "chosen",
  "head"
 ],
 "duplicates.js": [
  "copied"
 ],
 "e2e.js": [
  "H",
  "home",
  "i",
  "j",
  "steps"
 ],
 "elements.js": [
  "pager",
  "verdict"
 ],
 "health.js": [
  "fresh",
  "pager",
  "writeCard"
 ],
 "insights.js": [
  "body",
  "controls",
  "tabs"
 ],
 "jobdetail.js": [
  "groups",
  "review"
 ],
 "joblists.js": [
  "s"
 ],
 "jobs.js": [
  "links",
  "perm"
 ],
 "keywords.js": [
  "k"
 ],
 "notifications.js": [
  "fallback",
  "field",
  "intro",
  "perm",
  "s"
 ],
 "projects.js": [
  "back",
  "base",
  "id",
  "own",
  "records",
  "rows",
  "word"
 ],
 "quality.js": [
  "l",
  "v"
 ],
 "sapspy.js": [
  "i",
  "k"
 ],
 "start.js": [
  "acts"
 ],
 "testcases.js": [
  "k"
 ],
 "usage.js": [
  "k"
 ]
}
PLAIN_VALUES = {
 "app.js": [
  "item.link",
  "parent.id",
  "sec.id"
 ],
 "forms.js": [
  "f.max",
  "f.min"
 ],
 "ui.js": [
  "count"
 ],
 "admin.js": [
  "a.journeys",
  "a.pages",
  "notApplied.length",
  "o.installed.length",
  "o.running.length"
 ],
 "appmap.js": [
  "d.page_types.length",
  "d.source.id",
  "s.n",
  "v.links_to"
 ],
 "build.js": [
  "a.data.length",
  "a.keywords.length",
  "a.pages.length",
  "a.tests.length",
  "r.issues",
  "r.locators",
  "s.built",
  "s.edit_problems",
  "s.edited",
  "s.keywords",
  "s.reused",
  "s.test_cases",
  "s.unused"
 ],
 "buildreview.js": [
  "KIND_ROUTE.build",
  "KIND_ROUTE.run",
  "b.located",
  "b.risks.length",
  "b.steps",
  "d.builds.length",
  "d.passed",
  "d.run_failed",
  "d.steps.length",
  "f.minus",
  "f.plus"
 ],
 "buildtrend.js": [
  "KIND_ROUTE.build",
  "b",
  "p.passed",
  "p.plan_ran",
  "p.plan_reused",
  "p.with_run",
  "t.builds",
  "t.failed",
  "t.pass_share",
  "t.passed",
  "t.plan_reused",
  "t.with_run"
 ],
 "caseupload.js": [
  "t.key",
  "t.source.rows[0]",
  "t.source.rows[1]"
 ],
 "command.js": [
  "a.error",
  "a.warn",
  "c.acknowledged",
  "c.error",
  "c.warn",
  "d.total",
  "k.CANCELLED",
  "k.DONE",
  "k.FAILED",
  "k.total",
  "x.count",
  "x.key"
 ],
 "completeness.js": [
  "done",
  "r.depth",
  "r.level"
 ],
 "costs.js": [
  "days",
  "t.byDay",
  "t.byStage",
  "t.sum"
 ],
 "discovery.js": [
  "r.journey.checkpoints.length",
  "r.journey.steps"
 ],
 "duplicates.js": [
  "d.min_shared",
  "d.no_steps.length",
  "d.opening_group",
  "d.step_cap",
  "d.tests",
  "o.tests.length",
  "p.shared_steps",
  "p.steps[0]",
  "p.steps[1]",
  "t.of",
  "t.uses"
 ],
 "e2e.js": [
  "FLOW",
  "ROUTE.dupscen",
  "ROUTE.runs",
  "ROUTE.scenario",
  "USES[f.uses][0]",
  "USES[f.uses][1]",
  "draft.items.length",
  "missing"
 ],
 "elements.js": [
  "RUNS_SHOWN",
  "c.absent",
  "c.ambiguous",
  "c.scans",
  "c.unique",
  "cur.absent",
  "cur.ambiguous",
  "cur.scans",
  "cur.unique",
  "d.fixes.length",
  "d.locators.length",
  "r.check.ambiguous.length",
  "r.check.scans",
  "r.check.unique",
  "r.check.values",
  "s.elements",
  "s.fragile_content",
  "s.fragile_controls",
  "s.hidden",
  "s.no_unique_selector",
  "s.on_every_page",
  "s.pages",
  "s.same_selector_elsewhere",
  "s.shared",
  "s.states",
  "s.used",
  "shown.length"
 ],
 "exec.js": [
  "data.pending",
  "n"
 ],
 "frameworks.js": [
  "f.name"
 ],
 "guide.js": [
  "r.permissions.length",
  "roles.permissions.length"
 ],
 "health.js": [
  "c.pages",
  "c.planned",
  "d.candidates",
  "d.known",
  "e.pages",
  "v.history.length",
  "v.journeys.length",
  "v.pages.length",
  "v.recordings.count",
  "x.pages",
  "x.planned"
 ],
 "jobdetail.js": [
  "KIND_ROUTE.build",
  "n",
  "p.options.max_depth",
  "p.options.max_minutes_per_page",
  "p.options.max_states_per_page",
  "s.out",
  "s.pages",
  "t.located",
  "t.steps",
  "t.supervisor.warnings.length",
  "tests.length"
 ],
 "jobs.js": [
  "KIND_ROUTE[kind]"
 ],
 "keywords.js": [
  "c.line",
  "d.counts.files",
  "d.counts.keywords",
  "d.counts.test_files",
  "d.counts.tests",
  "k.file_name",
  "k.line",
  "u.line"
 ],
 "projects.js": [
  "plan.apps.length",
  "plan.files",
  "plan.items.length",
  "plan.tests.length"
 ],
 "quality.js": [
  "tt.not_ran_steps",  # TEL-B: a count from the server
  "STATE_BADGE[r.state]",
  "c.failing",
  "c.flaky",
  "c.quarantined",
  "c.stable",
  "c[\"too few\"]",
  "d.min_runs",
  "d.quarantine_score",
  "d.release_after",
  "d.window",
  "r.avg_s",
  "r.fails",
  "r.flips",
  "r.last_s",
  "r.runs",
  "r.score",
  "r.slower_pct",
  "t.causes.length",
  "tt.avg_test_s",
  "tt.failed_steps",
  "tt.jobs",
  "tt.passed",
  "tt.tests"
 ],
 "roles.js": [
  "r.members"
 ],
 "sapspy.js": [
  "r.steps",
  "s.script.length"
 ],
 "start.js": [
  "STATE_WORD[s.state]",
  "finished",
  "href",
  "s.quick",
  "s.state",
  "steps.length"
 ],
 "testcases.js": [
  "bin.length",
  "loose.length"
 ],
 "usage.js": [
  "d.counts.keywords",
  "d.counts.scenarios",
  "d.counts.tests",
  "d.counts.unused"
 ],
 "users.js": [
  "st.recovery_left"
 ]
}

# e2e.js was split into e2e/*.js (ARC-62): the same reviewed spots, now by file; list.js's are its caller's words
# and the pager's own HTML.
for _group in (HTML_PARTS, PLAIN_VALUES):
    _group.pop("e2e.js", None)
# The scenario editor was split again into e2e/editor/*.js: each spot is now in the file that holds it.
HTML_PARTS.update({"scenarios.js": ["H", "home", "i", "steps"], "pages.js": ["i", "j"], "list.js": ["empty", "pager", "body"],
                   "data.js": ["H", "home", "i"], "flow.js": ["H", "home"], "header.js": ["steps"], "runtab.js": ["H", "home"],
                   "tabs.js": ["H", "home"], "preview.js": ["H"], "blocks.js": ["H"]})
PLAIN_VALUES.update({"scenarios.js": ["FLOW", "ROUTE.dupscen", "ROUTE.runs", "draft.items.length", "missing"],
                     "flow.js": ["missing"], "tabs.js": ["FLOW"],
                     "pages.js": ["FLOW", "ROUTE.runs", "ROUTE.scenario", "USES[f.uses][0]", "USES[f.uses][1]"],
                     "runs.js": ["ROUTE.runs"]})
# The persona's steps done by hand (runtab.js handNote; tabs.js picker: <optgroup>/<option> tags) are HTML built
# from esc(...) pieces; tabs.js i is the index of a value in its list (a number).
HTML_PARTS["runtab.js"].append("handNote")
HTML_PARTS["tabs.js"] += ["i", "picker"]
# FEA-04's path finder (options: <option> tags each built with esc).
HTML_PARTS.update({"maptools.js": ["options"]})
# The load page's period numbers and refused counts (numbers), the not-run-again rows (inside one esc(...) of the
# whole line), and the learning page's fixed words and its two parts built from esc(...) pieces.
for _group, _more in ((PLAIN_VALUES, {"admin.js": ["n", "f.refused_own", "f.refused_background"],
                                      "jobdetail.js": ["p.not_rerun.length", "r.id", "r.why"],
                                      "learning.js": ["NOT_RECORDED"]}),
                      (HTML_PARTS, {"learning.js": ["warn", "skipped"]})):
    for _file, _exprs in _more.items():
        _group[_file] = list(_group.get(_file, [])) + _exprs

SAFE = {}
for _group, _why in ((HTML_PARTS, "HTML built in the view from esc(...) parts, or a fixed attribute or word"),
                     (PLAIN_VALUES, "a number, an index, a server-side id or enum, or a fixed route")):
    for _file, _exprs in _group.items():
        for _expr in _exprs:
            SAFE[(_file, _expr)] = _why


def template_at(src, i):
    """The ${...} expressions at the top level of the template literal starting at src[i] == '`'."""
    exprs, i = [], i + 1
    while i < len(src) and src[i] != "`":
        if src[i] == "\\":
            i += 2
        elif src.startswith("${", i):
            depth, j = 1, i + 2
            while depth and j < len(src):
                c = src[j]
                if c == "`":
                    j = template_at_end(src, j)
                    continue
                if c in "'\"":
                    k = j + 1
                    while k < len(src) and src[k] != c:
                        k += 2 if src[k] == "\\" else 1
                    j = k + 1
                    continue
                depth += (c == "{") - (c == "}")
                j += 1
            exprs.append(src[i + 2:j - 1].strip())
            i = j
        else:
            i += 1
    return exprs


def template_at_end(src, i):
    i += 1
    while i < len(src) and src[i] != "`":
        if src[i] == "\\":
            i += 2
        elif src.startswith("${", i):
            depth, j = 1, i + 2
            while depth and j < len(src):
                if src[j] == "`":
                    j = template_at_end(src, j)
                    continue
                depth += (src[j] == "{") - (src[j] == "}")
                j += 1
            i = j
        else:
            i += 1
    return i + 1


PLAIN = re.compile(r"^[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*|\[[^\]]+\])*$")


def raw_reads(expr, out):
    if expr.startswith("esc("):
        return
    if PLAIN.match(expr):
        out.append(expr)
        return
    i = 0
    while i < len(expr):
        if expr[i] == "`":
            for inner in template_at(expr, i):
                raw_reads(inner, out)
            i = template_at_end(expr, i)
        else:
            i += 1


def unescaped(src):
    found = []
    for m in SINK.finditer(src):
        for expr in template_at(src, m.end()):
            reads = []
            raw_reads(expr, reads)
            found += [(src.count("\n", 0, m.end()) + 1, r) for r in reads]
    return found


class EscapingSource(unittest.TestCase):
    def test_the_checker_flags_a_raw_interpolation(self):
        self.assertEqual(unescaped("el.innerHTML = `<b>${name}</b> ${esc(x)}`;"), [(1, "name")])
        self.assertEqual(unescaped("el.insertAdjacentHTML('beforeend', `<i>${v.a}</i>`);"), [(1, "v.a")])
        self.assertEqual(unescaped("el.innerHTML += `<i>${esc(a)}</i>`;"), [])

    def test_html_templates_interpolate_only_through_esc(self):
        bad = []
        for path in sorted(JS.rglob("*.js")):
            for line, expr in unescaped(path.read_text(encoding="utf-8")):
                if (path.name, expr) not in SAFE:
                    bad.append(f"{path.relative_to(JS)}:{line} ${{{expr}}}")
        self.assertEqual(bad, [], "raw interpolation into HTML (use esc(...), or add the spot to SAFE with a reason)")


if __name__ == "__main__":
    unittest.main()
