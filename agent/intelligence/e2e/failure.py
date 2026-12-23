"""Why a step failed, in a line a business tester can read: the first failing test of a step's output.xml (a Robot
step's own, or the one a Playwright step's report was made into), the deepest keyword that failed in it, its message
(short) and the screenshot taken for the failure (the last one logged in that test, its teardown included).

    first_failure(output_xml, step_dir)  ->  {"test", "keyword", "message", "screenshot", "failed_tests"} or None
    all_skipped(output_xml)              ->  True when the step had tests and every one was skipped (BUG-79)

"screenshot" is a file inside step_dir (relative to it, with /): a screenshot the library saved next to output.xml
(Browser, SeleniumLibrary: <img src="...png">), or one embedded in the log (a Playwright step's, as a data: URI)
saved as failure-screenshot.<ext>. None when the test logged none.

The run summary (run.json) keeps it per step; the runs list, the dashboard and the notifications show it.
"""
import base64
import html
import re
import xml.etree.ElementTree as ET
from pathlib import Path

SHORT = 300                                     # characters of a message kept for the summary
IMAGE = re.compile(r"""<(?:img|a)\b[^>]*?\b(?:src|href)\s*=\s*["']([^"']+)["']""", re.I)
DATA_URI = re.compile(r"^data:(image/(png|jpe?g|gif|webp));base64,(.+)$", re.I | re.S)
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")
BODY = ("kw", "for", "iter", "if", "branch", "try", "while", "group", "return", "break", "continue", "error")


def short(text, limit=SHORT):
    """One line of at most limit characters (the rest: ...)."""
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def _status(element):
    status = element.find("status")
    return status.get("status") if status is not None else None


def _failed_keyword(element):
    """The deepest failing keyword under element (depth first, the first failure), with its message: (name, text)."""
    for child in element:
        if child.tag not in BODY or _status(child) != "FAIL":
            continue
        deeper = _failed_keyword(child)
        if deeper[0]:
            return deeper
        if child.tag == "kw":
            message = next((m.text for m in child.findall("msg") if m.get("level") == "FAIL" and m.text), None)
            message = message or (child.find("status").text or "")
            return child.get("name") or "", message
        return None, (child.find("status").text or "")
    return None, ""


def _screenshot(test, step_dir):
    """The last image the test logged (its keywords, its teardown): a file in step_dir, relative, or None."""
    sources = []
    for message in test.iter("msg"):
        if message.get("html") not in ("true", "yes") or not message.text:
            continue
        sources += IMAGE.findall(message.text)
    for source in reversed(sources):
        source = html.unescape(source)
        found = _image_file(source, step_dir)
        if found:
            return found
    return None


def _image_file(source, step_dir):
    step_dir = Path(step_dir)
    data = DATA_URI.match(source)
    if data:
        ext = ".jpg" if data.group(2).lower().startswith("jp") else f".{data.group(2).lower()}"
        target = step_dir / f"failure-screenshot{ext}"
        try:
            target.write_bytes(base64.b64decode(data.group(3), validate=False))
        except (OSError, ValueError):
            return None
        return target.name
    if "://" in source or source.startswith(("/", "\\", "data:")) or not source.lower().endswith(IMAGE_EXT):
        return None
    root = step_dir.resolve()
    path = (root / source).resolve()
    if root not in path.parents or not path.is_file():         # only a file of the step's own folder
        return None
    return path.relative_to(root).as_posix()


def first_failure(output, step_dir=None):
    """The first failing test of output.xml: {test, keyword, message, screenshot, failed_tests}; None when no test
    failed or the file cannot be read."""
    try:
        root = ET.parse(str(output)).getroot()
    except (OSError, ET.ParseError):
        return None
    failed = [t for t in root.iter("test") if _status(t) == "FAIL"]
    if not failed:
        suite = root.find("suite")                          # a suite setup that failed: no test ran
        if suite is not None and _status(suite) == "FAIL":
            keyword, message = _failed_keyword(suite)
            text = message or (suite.find("status").text or "")
            return {"test": "", "keyword": keyword or "", "message": short(text), "screenshot": None,
                    "failed_tests": 0} if text or keyword else None
        return None
    test = failed[0]
    keyword, message = _failed_keyword(test)
    message = message or (test.find("status").text or "")
    return {"test": test.get("name") or "", "keyword": keyword or "", "message": short(message),
            "screenshot": _screenshot(test, step_dir or Path(output).parent), "failed_tests": len(failed)}


def all_skipped(output, step_dir=None):
    """True when output.xml has tests and every one of them was skipped: the step ran nothing (BUG-79)."""
    try:
        root = ET.parse(str(output)).getroot()
    except (OSError, ET.ParseError):
        return False
    statuses = [_status(t) for t in root.iter("test")]
    return bool(statuses) and all(s == "SKIP" for s in statuses)


def reason_of(failure, failed_tests=None):
    """The step's reason in one line: '<keyword>: <message>' (and how many tests failed, when more than one)."""
    if not failure:
        return ""
    text = failure["message"] or "failed"
    if failure.get("keyword") and not text.startswith(failure["keyword"]):
        text = f"{failure['keyword']}: {text}"
    count = failed_tests if failed_tests is not None else failure.get("failed_tests") or 0
    if count > 1:
        text += f" ({count} tests failed)"
    return short(text, SHORT + 40)
