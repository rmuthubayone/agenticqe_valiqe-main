"""
Export: a PDF of one platform screen (4.0.6), rendered by headless Chromium.

The page is opened with ?print=1 so the UI hides the sidebar and header and
marks the page ready (html data-ready="1") once the view has loaded its data.

Usage:
    pdf_bytes, path = render_pdf(paths, port, "#/exec/runs")
"""

import time

READY_TIMEOUT_MS = 30000


def render_pdf(paths, port, route, cookie=None, project=None):
    from playwright.sync_api import sync_playwright
    url = f"http://127.0.0.1:{port}/?print=1{route}"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    import re
    # the file name from the screen's address: letters, digits, - and _ only (never a path)
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", route.strip("#/")).strip("_")[:80] or "page"
    out = paths.exports / f"{name}-{stamp}.pdf"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            if cookie:      # sign-in on: the export sees the screen as the person who asked for it
                name, _, value = cookie.partition("=")
                context.add_cookies([{"name": name, "value": value, "domain": "127.0.0.1", "path": "/"}])
            if project:     # the screen of the asker's project, not the session's first one (BUG-28)
                from qeip.auth import PROJECT_HEADER
                context.set_extra_http_headers({PROJECT_HEADER: project})
            page = context.new_page()
            page.goto(url, wait_until="networkidle")
            # a selector, not a script: the page's content policy refuses script evaluated from a string
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)
            page.emulate_media(media="print")
            pdf = page.pdf(path=str(out), format="A4", landscape=True, print_background=True,
                           margin={"top": "12mm", "bottom": "12mm", "left": "10mm",
                                   "right": "10mm"})
        finally:
            browser.close()
    return pdf, out
