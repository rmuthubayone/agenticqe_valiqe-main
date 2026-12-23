"""
Pages of reference tests and of scans - the page filter of page queries.

A reference test names the pages it works on in its own words: "Open
the storefront", "Proceed to the cart page", "Order Details page is
opened", "Navigate to any PDP". A scan names its page in its label,
title and URL. Nothing here knows an application's pages; all names
come from the tests and the scans.

Tests -> page segments (page_segments):
  - entry: opening the site itself ("open the storefront / site /
    application", a URL with no path) is the landing page;
  - named: "<name> page|screen", or the object of a navigation verb
    ("proceed to checkout"). A navigation object without a page noun
    counts only when tests name it with a page noun elsewhere (the
    corpus' page names) or when it is an abbreviation ("PDP");
  - a mention in a step applies from that step; in its expected
    result, from the next step. Steps before any mention: unknown page.
  The test's main page is the page with the most steps.

Scans -> page names (scan_page_names):
  - by name: the scan's label, title and URL path words (without the
    words of the site's host name) contain all words of a page name,
    or the initials of consecutive words spell an abbreviation; a URL
    with no path or the word "home" is the landing page;
  - by content (PageProfiles): pages named after their content ("Cruiser
    | Shop") carry no page-type name. Each frequent page name gets a
    profile - the words of the steps tests wrote on that page - and the
    scan takes the profile its controls fit best, when clearly ahead.

Usage (report of the page names in a tests file, and a scan's pages):
    python agent\\reference\\reader\\reference_pages.py --tests agent\\reference\\index\\full\\tests.jsonl
    python agent\\reference\\reader\\reference_pages.py --tests ... --scan <scan.json>
"""

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse


LANDING = "landing"

# Words that name the site or application itself (opening it lands on
# the landing page).
ENTRY_WORDS = {
    "site", "website", "storefront", "store", "application", "app",
    "portal", "homepage", "home", "url", "webpage",
}

PAGE_NOUNS = {"page", "screen"}

# Not part of a page's name.
NAME_QUALIFIERS = {"landing", "web"}

NAVIGATION = re.compile(
    r"\b(?:open|opens|opening|go(?:es)?\s+to|navigate[sd]?\s+to|proceed(?:s|ed)?\s+to|"
    r"redirect(?:s|ed)?\s+to|land(?:s|ed)?\s+on|return(?:s|ed)?\s+to|back\s+to|"
    r"visit(?:s|ed)?|access(?:es|ed)?|taken\s+to)\s+(?P<object>[^\n]{1,80})",
    re.IGNORECASE,
)

# "<name> page" / "<name> screen".
NAMED_PAGE = re.compile(r"(?P<name>(?:[\w&'’]+\s+){1,4}?)(?:page|screen)\b", re.IGNORECASE)

# "Storefront is opened".
OPENED = re.compile(
    r"(?P<name>(?:[\w&'’]+\s+){1,3}?)(?:is|are|was|gets?)\s+(?:opened|loaded|displayed)\b",
    re.IGNORECASE,
)

# Logging in to a site names it ("Login to example.com", "Log in to BM").
LOGIN = re.compile(
    r"\b(?:log\s*-?\s*in|sign\s*-?\s*in)\s+(?:to|on|into)\s+(?P<object>[^\n]{1,80})",
    re.IGNORECASE,
)

# A URL, or a bare domain ("example.com/path"), at the start of an
# object. A bare domain needs a common top-level domain: "Cart.Verify"
# is a missing space, not an address.
ADDRESS = re.compile(
    r"(?:https?://(?:[\w-]+\.)*[\w-]+|(?:[\w-]+\.)+(?:com|net|org|io|co|uk|us|eu|de|fr|in|au|ca|info|biz|app|dev))"
    r"(?::\d+)?(?P<path>/[^\s'\"<>),]*)?\b",
    re.IGNORECASE,
)

# A page name stops at these words (reading from the noun backwards, or
# from the navigation verb forwards).
BREAK_WORDS = {
    "a", "an", "the", "any", "some", "another", "each", "every", "this",
    "that", "these", "those", "same", "different", "current", "new",
    "next", "previous", "whole", "entire", "following", "respective",
    "corresponding", "appropriate", "required", "relevant", "specific",
    "certain", "given", "other", "one", "all", "its", "their", "your",
    "verify", "check", "scroll", "click", "tap", "open", "opened", "go",
    "navigate", "proceed", "redirect", "redirected", "return", "back",
    "see", "view", "refresh", "reload", "select", "is", "are", "was",
    "be", "on", "in", "to", "of", "at", "from", "into", "onto", "and",
    "or", "with", "for", "by", "as", "then", "via", "using", "where",
    "which", "if", "until", "after", "before", "when", "while", "user",
    "users", "customer", "shopper", "guest", "should", "will", "can",
    "must", "displayed", "shown", "loaded", "top", "bottom", "side",
    "down", "up", "same", "not", "no", "under", "over", "below", "above",
    "within", "without", "again", "also", "now", "still", "only",
}

# A navigation object starting with a quote names a control or a tab
# ("proceed to 'Reviews & Questions'"), not a page.
QUOTES = "'\"‘’“”"

MAX_NAME_WORDS = 3

# Abbreviations matched by the initials of a scan's words: at least
# this many letters ("Boots | Mens" does not spell "BM").
MIN_INITIALS = 3

# Landmark roles of the site-wide header, menus and footer: the same on
# every page, so they say nothing about which page a scan is.
SITE_CHROME_ROLES = {"banner", "navigation", "contentinfo", "search"}

# A page name without a page noun counts when tests name it with one in
# at least this many tests.
MIN_NAME_TESTS = 3

# Page profiles: names with at least this many tests, their most
# distinctive words.
MIN_PROFILE_TESTS = 10
PROFILE_WORDS = 60
# The best profile must fit at least this share and lead the second by
# this factor.
MIN_PROFILE_FIT = 0.15
PROFILE_LEAD = 1.2


# ============================================================
# Words
# ============================================================

def stem(word):
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]

    return word


def name_words(text):
    """
    Lowercase words of a page name, stemmed, without page nouns and
    qualifiers.
    """

    words = [stem(w) for w in re.findall(r"[a-z0-9]+", text.lower().replace("’", "'").replace("'s", ""))]

    return [w for w in words if w not in PAGE_NOUNS and w not in NAME_QUALIFIERS]


def is_abbreviation(word):
    return 2 <= len(word) <= 5 and word.isalpha() and word.isupper()


# ============================================================
# Mentions in a test
# ============================================================

def leading_name(text):
    """
    The name words at the start of a navigation object, up to the
    first break word (original case kept).
    """

    words = []

    for raw in re.findall(r"[\w&'’]+|[^\w\s]", text):
        if not re.match(r"[\w]", raw) or raw.lower() in BREAK_WORDS and words:
            break

        if raw.lower() in BREAK_WORDS:
            continue

        words.append(raw)

        if len(words) == MAX_NAME_WORDS:
            break

    return words


def trailing_name(text):
    """
    The name words at the end of the text before a page noun, back to
    the first break word.
    """

    words = []

    for raw in reversed(text.split()):
        if raw.lower() in BREAK_WORDS or len(words) == MAX_NAME_WORDS:
            break

        words.insert(0, raw)

    return words


def address_mention(path):
    path = (path or "").split("?")[0].strip("/")

    if not path:
        return (LANDING, "strong")

    words = name_words(" ".join(path.split("/")[-1:]).replace("-", " ").replace("_", " "))

    return (" ".join(words), "strong") if words else None


def object_mention(target):
    """
    (name or LANDING, kind) of a navigation object, or None.
    """

    target = target.lstrip()

    if not target or target[0] in QUOTES:
        return None

    words = leading_name(target)
    address = ADDRESS.match(target)
    lowered = {w.lower() for w in words}

    # A site address: its path names the page.
    if address:
        return address_mention(address.group("path"))

    if lowered & ENTRY_WORDS:
        return (LANDING, "strong")

    name = " ".join(name_words(" ".join(words)))

    if not name:
        return None

    rest = target.split(None, len(words))
    after = rest[len(words)].lower() if len(rest) > len(words) else ""

    if after.split()[:1] and after.split()[0] in PAGE_NOUNS:
        return (name, "strong")

    if len(words) == 1 and is_abbreviation(words[0]):
        return (name, "abbreviation")

    return (name, "weak")


def mentions(text):
    """
    [(position, name or LANDING, kind)] in a text; kind "strong" (page
    noun, entry word, URL), "weak" (navigation object) or "abbreviation".
    """

    text = str(text or "")
    found = []

    for pattern in (NAVIGATION, LOGIN):
        for match in pattern.finditer(text):
            mention = object_mention(match.group("object"))

            # Logging in names a site, not a page inside it.
            if mention and (pattern is NAVIGATION or mention[0] == LANDING or mention[1] == "abbreviation"):
                found.append((match.start(), *mention))

            # A name written as two words ("check out" / "checkout"):
            # counts when tests use the joined word as a page name.
            target = match.group("object").lstrip()
            first_two = re.findall(r"[a-z]+", target.lower())[:2]

            if (pattern is NAVIGATION and len(first_two) == 2 and target[:1] not in QUOTES
                    and (not mention or mention[1] == "weak")):
                found.append((match.start(), stem("".join(first_two)), "weak"))

    for pattern in (NAMED_PAGE, OPENED):
        for match in pattern.finditer(text):
            words = trailing_name(match.group("name"))
            lowered = {w.lower() for w in words}

            if not words:
                continue

            if lowered & ENTRY_WORDS:
                found.append((match.start("name"), LANDING, "strong"))
                continue

            name = " ".join(name_words(" ".join(words)))

            if name and pattern is NAMED_PAGE:
                found.append((match.start("name"), name, "strong"))

    # One mention per name and position, in text order.
    return sorted(set(found))


def corpus_page_names(records):
    """
    Page names tests write with a page noun, with their test counts.
    """

    counts = Counter()

    for record in records:
        names = set()

        for step in record["steps"]:
            for field in ("text", "expected", "data"):
                names.update(name for _, name, kind in mentions(step.get(field)) if kind == "strong")

        counts.update(names)

    return counts


def page_segments(record, known_names):
    """
    [{"page", "steps": [n, ...]}] of a test, in step order; page None
    before the first mention. A weak mention counts only when it is a
    known page name.
    """

    def accepted(found):
        return [
            name for _, name, kind in found
            if kind != "weak" or name in known_names
        ]

    if not record["steps"]:
        found = accepted(mentions(record.get("title")))
        return [{"page": found[-1], "steps": []}] if found else []

    segments = []
    current = None
    carried = None

    for step in record["steps"]:
        if carried:
            current = carried
            carried = None

        own = accepted(mentions(step.get("data")) + mentions(step.get("text")))

        if own:
            current = own[-1]

        result = accepted(mentions(step.get("expected")))

        if result:
            carried = result[-1]

        if segments and segments[-1]["page"] == current:
            segments[-1]["steps"].append(step["n"])
        else:
            segments.append({"page": current, "steps": [step["n"]]})

    return segments


def main_page(segments):
    steps = Counter()
    last = {}

    for order, segment in enumerate(segments):
        if segment["page"]:
            steps[segment["page"]] += len(segment["steps"]) or 1
            last[segment["page"]] = order

    if not steps:
        return None

    return max(steps, key=lambda page: (steps[page], last[page]))


def add_pages(records):
    """
    Sets "pages" (segments) and "main_page" on each record. Returns
    the corpus' page names {name: tests}.
    """

    counts = corpus_page_names(records)
    known = {name for name, tests in counts.items() if tests >= MIN_NAME_TESTS}

    for record in records:
        segments = page_segments(record, known)
        record["pages"] = segments
        record["main_page"] = main_page(segments)

    return {name: counts[name] for name in sorted(known, key=lambda n: -counts[n])}


# ============================================================
# Pages of a scan
# ============================================================

def split_words(text):
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))

    return re.findall(r"[a-z0-9]+", text.lower())


def scan_words(info):
    """
    Ordered name words of a scan (title, label, URL path), without the
    words of the site's host name.
    """

    host = set(split_words((urlparse(info.get("url") or "").hostname or "").replace(".", " ")))
    path = urlparse(info.get("url") or "").path
    words = []

    for text in (info.get("title"), info.get("page"), path.replace("/", " ")):
        words += [stem(w) for w in split_words(str(text or "").replace("_", " ").replace("-", " "))]

    return [w for w in words if w not in host and w not in PAGE_NOUNS]


def is_landing(info):
    path = urlparse(info.get("url") or "").path.strip("/")

    return (bool(info.get("url")) and not path) or "home" in scan_words(info)


def names_by_name(info, page_names):
    """
    Page names of the corpus the scan's own words spell out.
    """

    words = scan_words(info)
    word_set = set(words)
    initials = {
        "".join(w[0] for w in words[start:end])
        for start in range(len(words))
        for end in range(start + MIN_INITIALS, min(start + 5, len(words)) + 1)
    }
    found = []

    for name in page_names:
        parts = name.split()

        if parts and set(parts) <= word_set:
            found.append(name)
        elif len(parts) == 1 and parts[0] in initials:
            found.append(name)

    if is_landing(info):
        found.insert(0, LANDING)

    return found


class PageProfiles:
    """
    Words tests write on each frequent page (from the page segments),
    weighted by how distinctive they are across pages.
    """

    def __init__(self, records):
        words_by_page = {}
        tests_by_page = Counter()

        for record in records:
            if record.get("duplicate_of"):
                continue

            by_step = {step["n"]: step for step in record["steps"]}
            seen = set()

            for segment in record.get("pages", []):
                page = segment["page"]

                # The landing page is known by its address, and its
                # segments hold the steps before a test navigates.
                if not page or page == LANDING:
                    continue

                seen.add(page)
                bag = words_by_page.setdefault(page, Counter())

                for n in segment["steps"]:
                    step = by_step[n]
                    bag.update(control_words(f"{step['text']} {step.get('expected', '')}"))

            tests_by_page.update(seen)

        pages = [p for p, tests in tests_by_page.items() if tests >= MIN_PROFILE_TESTS]
        document_frequency = Counter(w for p in pages for w in words_by_page[p])
        self.profiles = {}

        for page in pages:
            # Tests name the page ("PDP"); the page itself does not.
            bag = Counter({w: c for w, c in words_by_page[page].items() if w not in page.split()})
            total = sum(bag.values()) or 1
            weights = {
                word: (count / total) * math.log(1 + len(pages) / document_frequency[word])
                for word, count in bag.items()
            }
            top = sorted(weights, key=lambda w: -weights[w])[:PROFILE_WORDS]
            self.profiles[page] = {word: weights[word] for word in top}

        self.tests = {p: tests_by_page[p] for p in pages}

    def fit(self, scan_text_words):
        """
        [(page, share of the profile's weight present on the scan)],
        best first.
        """

        present = set(scan_text_words)
        scores = []

        for page, profile in self.profiles.items():
            total = sum(profile.values()) or 1
            scores.append((page, round(sum(w for word, w in profile.items() if word in present) / total, 3)))

        return sorted(scores, key=lambda item: -item[1])


def control_words(text):
    return {stem(w) for w in re.findall(r"[a-z]+", str(text or "").lower()) if len(w) > 2 and w not in BREAK_WORDS}


def scan_page_names(info, elements, page_names, profiles=None):
    """
    {"by_name": [...], "by_content": [(page, fit)], "pages": [...]}:
    the corpus page names a scan is.
    """

    by_name = names_by_name(info, page_names)
    by_content = []

    if profiles is not None:
        labels = " ".join(
            str(element.get(field) or "")
            for element in elements
            if (element.get("section") or {}).get("role") not in SITE_CHROME_ROLES
            for field in ("accessible_name", "text", "placeholder", "title")
        )
        fits = profiles.fit(control_words(labels))
        best = fits[0] if fits else None
        second = fits[1][1] if len(fits) > 1 else 0

        if best and best[1] >= MIN_PROFILE_FIT and best[1] >= second * PROFILE_LEAD:
            by_content = [best]

        by_content_all = fits[:5]
    else:
        by_content_all = []

    pages = list(dict.fromkeys(by_name or [page for page, _ in by_content]))

    return {"by_name": by_name, "by_content": by_content, "top_fits": by_content_all, "pages": pages}


# ============================================================
# Entry
# ============================================================

def main(argv=None):

    parser = argparse.ArgumentParser(description="Pages of reference tests and scans")
    parser.add_argument("--tests", type=Path, required=True)
    parser.add_argument("--scan", type=Path, nargs="*", default=[])
    parser.add_argument("--top", type=int, default=40)
    args = parser.parse_args(argv)

    with open(args.tests, encoding="utf-8") as file:
        records = [json.loads(line) for line in file if line.strip()]

    names = add_pages(records)
    unique = [r for r in records if not r.get("duplicate_of")]
    mains = Counter(r["main_page"] for r in unique)

    print(f"Page names (with a page noun in >= {MIN_NAME_TESTS} tests): {len(names)}")
    print("Main page of the unique tests:")

    for page, count in mains.most_common(args.top):
        print(f"  {count:5}  {page}")

    if args.scan:
        import reference_index

        profiles = PageProfiles(records)

        for path in args.scan:
            info, elements = reference_index.load_page_elements(path)
            result = scan_page_names(info, elements, names, profiles)
            print(f"\n{path}\n  {info}\n  by name: {result['by_name']}\n  by content: {result['top_fits']}"
                  f"\n  -> {result['pages']}")


if __name__ == "__main__":
    main()
