"""
The screens of a crawl (NEW-200): the crawl's pages and the snapshots test runs saved, one entry a screen.

A test run saves the page a step reached as a page folder of the crawl (captured-<test>-<step>: a snapshot).
A snapshot is no page of its own: it is a screen the crawl may know already. Each snapshot joins the screen of
the crawled page it matches - the same URL pattern (the crawl's page template: an id or number segment is '*'),
and among several screens of that pattern the one sharing a state with it (the same state fingerprint), else
the one of its page type, else the first. A snapshot no crawled page matches is a screen of its own (said so:
"unmatched"), and the next snapshot of that pattern joins it.

The crawled pages of one URL pattern and page type are one screen too: the records of a detail page
(/orders/17, /orders/18), a page crawled again as a flow, a page reached at two addresses. Test coverage counts
screens: a test that reaches any page or snapshot of a screen reaches the screen.

Usage:
    screens, host = join(pages, snapshots, template_of, shared_states)
"""

from pathlib import Path

FLOW = "flow:"          # crawl_site.py: a page crawled as a flow keeps its template after this mark


def template_of_url():
    """fn(url) -> the URL patterns it may have: the crawl's page_template (crawl_common.py, the one rule), with its
    '#' route and without it (a crawl that treats routes as pages keeps them in its templates, one that does not
    leaves them out)."""
    from qeip.commands import load_pipeline_module
    page_template = load_pipeline_module(Path(__file__).resolve().parents[2] / "src" / "crawl_common.py").page_template

    def forms(url):
        if not url:
            return []
        return list(dict.fromkeys([page_template(url, True), page_template(url, False)]))
    return forms


def _pattern(entry, template_of):
    """A crawled page's URL pattern: its site.json template (a flow's without the mark), else its URL's."""
    template = str(entry.get("template") or "")
    if template.startswith(FLOW):
        template = template[len(FLOW):]
    if template:
        return template
    forms = template_of(entry.get("url") or "")
    return forms[0] if forms else ""


def join(pages, snapshots, template_of, shared_states=lambda folder: ()):
    """
    pages: the crawled pages in map order [{folder, url, template, page_type}]; snapshots: the test runs'
    snapshots [{folder, url, page_type}]; template_of: fn(url) -> its URL patterns (template_of_url);
    shared_states: fn(snapshot folder) -> the crawled folders holding one of its states.
    -> (screens [{pattern, page_type, pages: [folder], snapshots: [folder], unmatched}], host {snapshot folder:
    the folder whose dot shows it: the crawled page sharing its state, else its screen's first page, else the
    unmatched screen's first snapshot}). A page or snapshot without a URL is a screen of its own.
    """
    screens, by_key, host = [], {}, {}
    for p in pages:
        pattern = _pattern(p, template_of)
        key = (pattern, p.get("page_type") or "") if pattern else ("", p["folder"])
        if key not in by_key:
            by_key[key] = len(screens)
            screens.append({"pattern": pattern, "page_type": p.get("page_type") or "", "pages": [],
                            "snapshots": [], "unmatched": False})
        screens[by_key[key]]["pages"].append(p["folder"])
    for s in snapshots:
        forms = template_of(s.get("url") or "")
        same = [i for i, sc in enumerate(screens) if forms and sc["pattern"] in forms]
        sharing = set(shared_states(s["folder"]) or ())
        pick = ([i for i in same if sharing & set(screens[i]["pages"])]
                or [i for i in same if s.get("page_type") and screens[i]["page_type"] == s.get("page_type")] or same)
        if pick:
            screen = screens[pick[0]]
            screen["snapshots"].append(s["folder"])
            on = [f for f in screen["pages"] if f in sharing] or screen["pages"] or screen["snapshots"]
            host[s["folder"]] = on[0]
            continue
        screens.append({"pattern": forms[0] if forms else "", "page_type": s.get("page_type") or "", "pages": [],
                        "snapshots": [s["folder"]], "unmatched": True})
        host[s["folder"]] = s["folder"]
    return screens, host
