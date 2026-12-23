"""
Which crawled page a page seen elsewhere is: a snapshot a test run captured, a page a run went through. The one
match every part uses that puts such a page beside the crawl's own (NEW-201: a captured page takes the type of the
crawled page it is; NEW-200: a run's page counted on the crawled page it is), so no two parts decide it apart.

The match, in order:
    1. the crawled pages of its page identity (page_identity SITE_PAGE: its path, its query's names - not their
       values -, a '#/' route when the crawl counts routes): '/transfer' is the crawled '/transfer', not
       '/transfer?from=<id>';
    2. else the crawled pages of its URL template (crawl_common.page_template: a segment holding a digit - a
       record's ID, a number - as '*'): '/accounts/<id>' is a crawled '/accounts/<other id>';
    and among several, the one whose state is most like it (the Jaccard similarity of their control kinds,
    page_signature), then the first in key order. No crawled page of its template: None - the caller decides
    (a type of its own, named after its title or URL path).

Usage:
    from page_match import crawled_page
    crawled_page("http://host/transfer", ["button|button|div"], [{"key": "transfer", "url": "http://host/transfer",
                 "signature": [...]}, ...])                       -> "transfer"
"""

from crawl_common import page_template
from page_identity import SITE_PAGE, page_identity


def _alike(first, second):
    first, second = set(first or ()), set(second or ())
    return len(first & second) / len(first | second) if first | second else 1.0


def crawled_page(url, signature, pages, routes=False):
    """
    The key of the crawled page this one is (see the module), else None. url: the page's URL (its first state's);
    signature: its control kinds (page_signature) or None; pages: the crawled pages, [{"key", "url": its first
    state's URL, "signature"}] (a page without a URL is left out); routes: the crawl's '#/' routes setting
    (page_identity.routes_setting: True, False or the route leads it learned).
    """

    if not url:
        return None
    rules = SITE_PAGE.but(routes=routes) if routes else SITE_PAGE
    pages = [page for page in pages or () if page.get("url")]
    for same in (lambda page: page_identity(page["url"], rules) == page_identity(url, rules),
                 lambda page: page_template(page["url"], routes) == page_template(url, routes)):
        found = [page for page in pages if same(page)]
        if found:
            return max(sorted(found, key=lambda page: str(page["key"])),
                       key=lambda page: _alike(signature, page.get("signature")))["key"]
    return None
