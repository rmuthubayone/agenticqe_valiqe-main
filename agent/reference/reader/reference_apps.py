"""
The application list of the reference tests.

End-to-end tests cross applications ("place the order on the
storefront, check it in BM, process it in SAP"). The user's list,
agent\\reference\\applications.json, names each application with all the
words tests use for it (any keyword selects it); the reader then splits
tests by application. The user writes that list. This script helps:

  - draft: writes a summary the user reads (applications.summary.md): the
    model's suggested applications and every candidate name by kind. The
    user moves the real applications into applications.json (created
    empty, never overwritten); names already in it are left out of the
    next summary;
  - check: what the list matches - tests per application and keyword,
    tests in two or more applications, keyword clashes.

How the summary is made:

  1. candidates (code): names written where tests switch systems - after
     "in / into / on / to / from / back to / go to / log in to / open"
     - and acronyms in title prefixes ("[AI - SFCC: ...]"). Only
     capitalised names (Teamwork, SAP, Business Manager); quoted text is
     a control's label and is skipped. Each candidate keeps its test
     count and example steps;
  2. grouping (local model, batches of BATCH names): per name, the
     application it is, or none (pages, controls, sites). Each batch
     sees the application names given so far, to reuse them. Code
     groups names by application name, joins an abbreviation to the
     application it spells ("BM" -> "Business Manager"), and checks the
     answer only uses listed names; names left out are unsorted;
  3. sites and pages are settled by code first (see settled_kind); the
     model only sees the rest.

Usage:
    python agent\\reference\\reader\\reference_apps.py draft --tests agent\\reference\\index\\full\\tests.jsonl
        [--min-tests 5] [--no-model] [--config ...] [--summary ...]
    python agent\\reference\\reader\\reference_apps.py check --tests agent\\reference\\index\\full\\tests.jsonl
"""

import argparse
import json
import re
import time
from collections import Counter
from pathlib import Path

import local_model
import reference_pages


REFERENCE_DIR = Path(__file__).resolve().parent.parent
# The user's list (edited by hand), the summary they read, the data behind it.
CONFIG_FILE = REFERENCE_DIR / "applications.json"
SUMMARY_FILE = REFERENCE_DIR / "applications.summary.md"
DRAFT_FILE = REFERENCE_DIR / "applications.draft.json"

MODEL = local_model.model_name()          # the model config's local model (agent/model_config.json)
NUM_CTX = 8192

# Candidates named in at least this many tests; at most this many sent
# to the model (most frequent first).
MIN_TESTS = 5
MAX_CANDIDATES = 300
EXAMPLES = 2
MAX_EXAMPLE_CHARS = 90
MAX_NAME_WORDS = 3

# Where tests switch systems: "<cue> <Name>".
CUE = re.compile(
    # Cue words in any case (steps start with "Open", "Log in"); the
    # name itself must be capitalised.
    r"\b(?i:in|into|on|to|from|via|within|back\s+to|go\s+to|navigate\s+to|proceed\s+to|"
    r"log\s*-?\s*in\s+to|sign\s*-?\s*in\s+to|login\s+to|open|access|using)\s+(?i:the\s+)?"
    r"(?P<name>[A-Z][\w&.\-]*(?:\s+[A-Z][\w&.\-]*){0,%d})" % (MAX_NAME_WORDS - 1),
)

# "[AI - SFCC: Checkout ...]": the prefix of a title.
TITLE_PREFIX = re.compile(r"^\s*\[(?P<prefix>[^\]]{1,120})\]")
ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]{1,6}\b")

QUOTED = re.compile(r"'[^'\n]{1,80}'|\"[^\"\n]{1,80}\"|â€˜[^â€™\n]{1,80}â€™|â€œ[^â€\n]{1,80}â€")

# Settled by code before the model (evidence in the tests' own words):
#   a site: followed by a site word ("on AUK site", "AEU and AUK
#   storefronts") in at least MIN_SITE_SHARE of its uses;
#   a page: written as "<name> page" in at least MIN_PAGE_TESTS tests.
SITE_WORDS = {"site", "sites", "storefront", "storefronts", "store", "stores", "locale", "locales"}
MIN_SITE_SHARE = 0.05
MIN_PAGE_TESTS = 5

# Capitalised only because they start a sentence or a label.
COMMON_WORDS = {
    "the", "a", "an", "this", "that", "step", "steps", "verify", "check",
    "click", "open", "go", "make", "user", "and", "or", "it", "all",
    "any", "each", "same", "new", "add", "enter", "select", "repeat",
    "note", "expected", "result", "desktop", "mobile", "tablet", "yes", "no",
}


# ============================================================
# Candidates
# ============================================================

def clean_name(name):
    words = name.strip(" .-").split()

    while words and words[-1].lower() in COMMON_WORDS:
        words.pop()

    while words and words[0].lower() in COMMON_WORDS:
        words.pop(0)

    return " ".join(words).strip(" .-:")


def names_in(text):
    text = QUOTED.sub(" ", str(text or ""))

    for match in CUE.finditer(text):
        name = clean_name(match.group("name"))

        if len(name) >= 2:
            yield name


def title_names(title):
    match = TITLE_PREFIX.match(str(title or ""))

    if match:
        yield from ACRONYM.findall(match.group("prefix"))


def find_candidates(records, min_tests=MIN_TESTS):
    """
    [{"name", "tests", "examples"}], most tests first: names (case
    ignored, most common spelling kept) in at least min_tests tests.
    """

    tests = Counter()
    spellings = {}
    examples = {}

    for record in records:
        if record.get("duplicate_of"):
            continue

        seen = set()

        for name in title_names(record.get("title")):
            seen.add(name.lower())
            spellings.setdefault(name.lower(), Counter())[name] += 1

        for step in record["steps"]:
            for field in ("text", "expected"):
                for name in names_in(step.get(field)):
                    key = name.lower()
                    seen.add(key)
                    spellings.setdefault(key, Counter())[name] += 1
                    found = examples.setdefault(key, [])
                    line = " ".join(str(step.get(field)).split())

                    if len(found) < EXAMPLES and line not in found:
                        found.append(line[:MAX_EXAMPLE_CHARS])

        tests.update(seen)

    return [
        {
            "name": spellings[key].most_common(1)[0][0],
            "tests": count,
            "examples": examples.get(key, []),
        }
        for key, count in tests.most_common()
        if count >= min_tests
    ]


def add_usage(candidates, records):
    """
    Adds "site_share" (uses followed by a site word) and "page_tests"
    (tests writing "<name> page") to each candidate.
    """

    unique = [r for r in records if not r.get("duplicate_of")]
    texts = [r["title"] for r in unique] + [
        str(step.get(field) or "") for r in unique for step in r["steps"] for field in ("text", "expected")
    ]
    blob = QUOTED.sub(" ", "\n".join(texts))
    page_tests = reference_pages.corpus_page_names(unique)

    for candidate in candidates:
        name = re.escape(candidate["name"])
        uses = 0
        site_uses = 0

        # The name, then (after a list of other names) the next word.
        for match in re.finditer(rf"\b{name}\b(?:\s*(?:[&/,]|and|or)\s*[\w.]+)*\s*(\w*)", blob):
            uses += 1
            site_uses += match.group(1).lower() in SITE_WORDS

        candidate["site_share"] = round(site_uses / uses, 3) if uses else 0.0
        candidate["page_tests"] = page_tests.get(" ".join(reference_pages.name_words(candidate["name"])), 0)


def settled_kind(candidate):
    """
    (kind, reason) when the tests' own words settle it, else None.
    """

    if candidate["site_share"] >= MIN_SITE_SHARE:
        return "site, country or language", f"followed by a site word in {candidate['site_share']:.0%} of uses"

    if candidate["page_tests"] >= MIN_PAGE_TESTS:
        return "page or screen", f"written as '<name> page' in {candidate['page_tests']} tests"

    return None


# ============================================================
# Grouping (local model)
# ============================================================

# One answer per name, a batch at a time: a 3B model asked to group a
# long list at once keeps writing and never closes its JSON.
BATCH = 20
MAX_ANSWER_TOKENS = 1600
NOT_APPLICATION = "-"

# A small model sorts into fixed kinds better than it writes "none".
APPLICATION_KIND = "application"
KINDS = [APPLICATION_KIND, "page or screen", "site, country or language", "control or section", "other"]

PROMPT = """You classify names found in manual test cases of a software project.
Tests often move between several systems (applications): for example an online
store, its admin back office, an ERP, a CRM, a payment, email or returns service.

For each name below choose its kind:
- "application": a separate system or tool a tester logs in to or works in
  (a back office, an ERP, a CRM, a CMS, a payment or email service);
- "page or screen": a page, screen or step inside an application (cart,
  checkout, product page, account page, an abbreviation of a page);
- "site, country or language": a site, store, brand, country, region, locale
  or language code;
- "control or section": a button, link, field, popup, header, footer, section;
- "other": anything else (a product, a person, a generic word).
For an application also give its usual full name ("{none}" otherwise). An
abbreviation and its full name are the same application: give both the same
full name.
{known}
Names (tests using it, an example):
{names}

Answer as JSON: {{"names": [{{"name": "<name as listed>", "kind": "<kind>", "application": "<full name or {none}>"}}]}}
One entry per listed name, in the listed order.
"""


def schema(names):
    return {
        "type": "object",
        "properties": {
            "names": {
                "type": "array",
                "minItems": len(names),
                "maxItems": len(names),
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "enum": names},
                        "kind": {"type": "string", "enum": KINDS},
                        "application": {"type": "string"},
                    },
                    "required": ["name", "kind", "application"],
                },
            },
        },
        "required": ["names"],
    }


def candidate_lines(candidates):
    return "\n".join(
        f"- {c['name']} ({c['tests']}) e.g. \"{c['examples'][0] if c['examples'] else ''}\""
        for c in candidates
    )


def ask_model(candidates, known, model=MODEL):
    names = [c["name"] for c in candidates]
    known_text = (
        "\nApplications named so far (reuse these names when it is the same one): "
        + ", ".join(sorted(known)) + "\n"
    ) if known else ""
    result = local_model.generate({
        "model": model,
        "prompt": PROMPT.format(known=known_text, names=candidate_lines(candidates), none=NOT_APPLICATION),
        "stream": False,
        "format": schema(names),
        "options": {"temperature": 0, "seed": 0, "num_ctx": NUM_CTX, "num_predict": MAX_ANSWER_TOKENS},
    }, "reference_apps")

    if result.get("done_reason") == "length":
        raise ValueError(f"answer cut off at {MAX_ANSWER_TOKENS} tokens")

    return json.loads(result["response"]).get("names", [])


def initials(name):
    return "".join(w[0] for w in re.findall(r"[A-Za-z0-9]+", name)).lower()


def group(candidates, answers):
    """
    (applications, not_applications, unsorted, invented) from the
    model's answers: names with the same application name form one
    application; a name the model left out is unsorted, a name not in
    the candidates is dropped (reported).
    """

    by_key = {c["name"].lower(): c for c in candidates}
    application_of = {}
    invented = []

    for answer in answers:
        key = str(answer.get("name", "")).strip().lower()

        if key not in by_key:
            invented.append(answer.get("name"))
        elif key not in application_of:
            is_application = answer.get("kind") == APPLICATION_KIND
            application_of[key] = (
                " ".join(str(answer.get("application") or "").split()) or by_key[key]["name"]
                if is_application else NOT_APPLICATION
            )

    titles = {}

    for key, title in application_of.items():
        if title and title != NOT_APPLICATION and title.lower() not in {"none", "no", "n/a"}:
            titles.setdefault(title.lower(), title)

    # An application written as an abbreviation of another ("BM" and
    # "Business Manager") is the other.
    merged = {}

    for lower, title in titles.items():
        full = next(
            (other for other in titles if other != lower and " " in other
             and initials(other) == lower.replace(" ", "")),
            lower,
        )
        merged[lower] = titles[full]

    applications = {}
    not_applications = []

    for candidate in candidates:
        key = candidate["name"].lower()

        if key not in application_of:
            continue

        title = merged.get(application_of[key].lower())

        if not title:
            not_applications.append(candidate["name"])
            continue

        entry = applications.setdefault(title, {"keywords": [], "evidence": {}})
        entry["keywords"].append(candidate["name"])
        entry["evidence"][candidate["name"]] = {"tests": candidate["tests"], "examples": candidate["examples"]}

    unsorted = [c["name"] for c in candidates if c["name"].lower() not in application_of]

    return applications, not_applications, unsorted, invented


def classify(candidates, model=MODEL):
    answers = []
    known = set()

    for start in range(0, len(candidates), BATCH):
        batch = candidates[start:start + BATCH]
        began = time.time()
        found = ask_model(batch, known, model)
        answers += found
        known.update(
            a["application"] for a in found
            if a.get("kind") == APPLICATION_KIND and a.get("application") not in (None, "", NOT_APPLICATION)
        )
        print(f"  batch {start // BATCH + 1}: {len(batch)} names, {time.time() - began:.0f}s")

    return answers


# ============================================================
# The user's application list (applications.json)
# ============================================================

CONFIG_TEMPLATE = {
    "_about": (
        "The applications the reference tests work in. One entry per system, with every name "
        "tests use for it (any keyword selects the application). Capitals-only keywords (SAP, BM) "
        "match in capitals only; others ignore case. Find candidates in applications.summary.md "
        "(reference_apps.py draft), then check the list with reference_apps.py check."
    ),
    "_example": {
        "Business Manager": {"keywords": ["BM", "Business Manager", "Merchant Tools"]},
    },
    "applications": {},
}


def ensure_config(path=CONFIG_FILE):
    """
    Writes the empty template when there is no list yet; never touches an
    existing one. True when it was created.
    """

    path = Path(path)

    if path.exists():
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(CONFIG_TEMPLATE, indent=4, ensure_ascii=False), encoding="utf-8")

    return True


def load_config(path=CONFIG_FILE):
    """
    ({application: [keywords]}, [problems]) of the user's list; an
    application's own name counts as a keyword. A missing file is an
    empty list; a list that cannot be read raises ValueError.
    """

    path = Path(path)

    if not path.exists():
        return {}, []

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ValueError(f"{path}: not valid JSON ({error})")

    entries = data.get("applications") if isinstance(data, dict) else None

    if not isinstance(entries, dict):
        raise ValueError(f'{path}: expected {{"applications": {{"<name>": {{"keywords": ["..."]}}}}}}')

    config = {}
    problems = []
    owner = {}

    for name, entry in entries.items():
        keywords = entry.get("keywords") if isinstance(entry, dict) else entry

        if not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords):
            raise ValueError(f'{path}: "{name}" needs "keywords": a list of words')

        own = list(dict.fromkeys(k.strip() for k in [name] + keywords))
        config[name] = own

        for keyword in own:
            first = owner.setdefault(keyword.lower(), name)

            if first != name:
                problems.append(f'"{keyword}" is a keyword of both "{first}" and "{name}" (counted for "{first}")')

    return config, problems


def keyword_owner(config):
    owner = {}

    for application, keywords in config.items():
        for keyword in keywords:
            owner.setdefault(keyword.lower(), application)

    return owner


def keyword_regex(keyword):
    # Acronyms match in capitals only: "US" is not "us".
    flags = 0 if keyword.isupper() else re.IGNORECASE

    return re.compile(rf"(?<!\w){re.escape(keyword)}(?!\w)", flags)


def test_text(record):
    parts = [record.get("title") or ""]

    for step in record["steps"]:
        parts += [str(step.get(field) or "") for field in ("text", "expected", "data")]

    return "\n".join(parts)


def check(tests_file, config_file):
    """
    What the list matches: unique tests per application and per keyword,
    tests in two or more applications (end to end), keyword clashes.
    """

    config, problems = load_config(config_file)

    with open(tests_file, encoding="utf-8") as file:
        records = [json.loads(line) for line in file if line.strip()]

    unique = [r for r in records if not r.get("duplicate_of")]
    texts = [test_text(r) for r in unique]
    tests_of = {}
    per_keyword = {}

    for application, keywords in config.items():
        tests_of[application] = set()

        for keyword in keywords:
            pattern = keyword_regex(keyword)
            found = {i for i, text in enumerate(texts) if pattern.search(text)}
            per_keyword[(application, keyword)] = len(found)
            tests_of[application] |= found

    seen = Counter(i for tests in tests_of.values() for i in tests)
    end_to_end = sum(1 for count in seen.values() if count >= 2)

    print(f"Applications: {len(config)} in {config_file}; {len(unique)} unique tests")

    for application, keywords in config.items():
        print(f"  {application}: {len(tests_of[application])} tests")

        for keyword in keywords:
            # The application's own name is a keyword too, but only the ones the user listed are flagged.
            unmatched = not per_keyword[(application, keyword)] and keyword != application
            note = "  <- matches no test" if unmatched else ""
            print(f"      {keyword}: {per_keyword[(application, keyword)]}{note}")

    print(f"Tests in no listed application: {len(unique) - len(seen)}")
    print(f"Tests in two or more applications (end to end): {end_to_end}")

    for problem in problems:
        print(f"WARNING: {problem}")

    return {
        "applications": {a: len(t) for a, t in tests_of.items()},
        "none": len(unique) - len(seen),
        "end_to_end": end_to_end,
        "problems": problems,
    }


# ============================================================
# Summary (what the user reads)
# ============================================================

def cell(text):
    return " ".join(str(text).split()).replace("|", "/")


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(cell(value) for value in row) + " |" for row in rows]

    return lines


def summary_text(info, rows, suggested):
    """
    Markdown: the model's suggested applications, then every candidate
    by kind, so a name the model judged wrongly is still seen.
    rows: one dict per candidate (see draft); suggested: {application:
    {"keywords": [...], "evidence": {keyword: {"tests", "examples"}}}}.
    """

    lines = [
        "# Application candidates",
        "",
        f"Made {info['made']} from `{info['tests_file']}`: {info['tests']} unique tests, "
        f"{len(rows)} names used in at least {info['min_tests']} tests"
        f"{' (names already in your list are left out)' if info['listed'] else ''}.",
        "",
        "**How to use:** read the sections below, decide which names are real applications, and add them to "
        f"`{info['config']}` as `\"<Application>\": {{\"keywords\": [\"<name>\", ...]}}` - one entry per system, "
        "with every name tests use for it. Then run `reference_apps.py check` to see what the list matches.",
        "",
        "The model's suggestions are hints: a small local model does not know your systems and its answers change "
        "from run to run. That is why every candidate is listed, not only the ones it liked. Names are sorted by "
        "the number of tests using them.",
        "",
    ]

    if info["used_model"]:
        lines += ["## 1. Suggested applications (model)", ""]

        if not suggested:
            lines += ["The model named no application.", ""]

        for application, entry in suggested.items():
            lines += [f"### {application}", ""]

            for keyword in entry["keywords"]:
                evidence = entry["evidence"].get(keyword, {})
                example = (evidence.get("examples") or [""])[0]
                lines.append(f"- **{keyword}** - {evidence.get('tests', '?')} tests" + (f" - e.g. \"{cell(example)}\"" if example else ""))

            lines.append("")

        if suggested:
            body = {name: {"keywords": entry["keywords"]} for name, entry in suggested.items()}
            lines += ["Copy-ready (paste what you accept into `applications`, edit the names and keywords):", "",
                      "```json", json.dumps(body, indent=4, ensure_ascii=False), "```", ""]

    sites = [r for r in rows if r["code_kind"] == "site"]
    pages = [r for r in rows if r["code_kind"] == "page"]
    others = [r for r in rows if not r["code_kind"] and r["model_kind"] and r["model_kind"] != "application"]
    unsorted = [r for r in rows if not r["code_kind"] and not r["model_kind"]]

    lines += [
        "## 2. Sites, stores, countries and locales (code)", "",
        "Names the tests write as \"on <name> site / storefront / locale\". Often the sites of one application: "
        "add them to its keywords when they are.", "",
        *table(["Name", "Tests", "Why"], [[r["name"], r["tests"], r["code_reason"]] for r in sites]), "",
        "## 3. Pages and screens (code)", "",
        "Names the tests write as \"<name> page\". Pages are handled by the page filter, not here.", "",
        *table(["Name", "Tests", "Why"], [[r["name"], r["tests"], r["code_reason"]] for r in pages]), "",
    ]

    if info["used_model"]:
        lines += [
            "## 4. Names the model did not call applications", "",
            "Look here for a system the model missed.", "",
            *table(["Name", "Tests", "Model says", "Example"],
                   [[r["name"], r["tests"], r["model_kind"], (r["examples"] or [""])[0]] for r in others]), "",
        ]

    lines += [
        "## 5. Names without a model opinion" if info["used_model"] else "## 4. Other names (no model used)", "",
        *table(["Name", "Tests", "Example"], [[r["name"], r["tests"], (r["examples"] or [""])[0]] for r in unsorted]), "",
    ]

    return "\n".join(lines)


# ============================================================
# Entry
# ============================================================

def draft(tests_file, out, summary, config_file, min_tests, use_model, model, max_candidates=MAX_CANDIDATES):
    with open(tests_file, encoding="utf-8") as file:
        records = [json.loads(line) for line in file if line.strip()]

    if ensure_config(config_file):
        print(f"Created the empty list {config_file} - add the applications you identify there")

    config, problems = load_config(config_file)
    owner = keyword_owner(config)
    unique = sum(1 for r in records if not r.get("duplicate_of"))

    candidates = find_candidates(records, min_tests)[:max_candidates]
    add_usage(candidates, records)
    listed = [c for c in candidates if c["name"].lower() in owner]
    settled = {c["name"]: settled_kind(c) for c in candidates if c not in listed and settled_kind(c)}
    sent = [c for c in candidates if c not in listed and c["name"] not in settled]

    print(f"Candidates: {len(candidates)} names in >= {min_tests} tests; {len(listed)} already in your list, "
          f"{len(settled)} settled by code{f', {len(sent)} to the model' if use_model else ''}")

    answers = []
    suggested = {}
    invented = []

    if use_model and sent:
        started = time.time()
        answers = classify(sent, model)
        suggested, _, _, invented = group(sent, answers)
        print(f"Model: {model}, {time.time() - started:.0f}s")

    answer_of = {}

    for answer in answers:
        answer_of.setdefault(str(answer.get("name", "")).strip().lower(), answer)

    rows = []

    for candidate in candidates:
        if candidate in listed:
            continue

        answer = answer_of.get(candidate["name"].lower(), {})
        kind, reason = settled.get(candidate["name"]) or (None, "")
        rows.append({
            "name": candidate["name"],
            "tests": candidate["tests"],
            "examples": candidate["examples"],
            "code_kind": "site" if kind and kind.startswith("site") else "page" if kind else None,
            "code_reason": reason,
            "model_kind": answer.get("kind"),
            "model_application": answer.get("application") if answer.get("kind") == APPLICATION_KIND else None,
        })

    info = {
        "made": time.strftime("%Y-%m-%d %H:%M"),
        "tests_file": str(tests_file),
        "tests": unique,
        "min_tests": min_tests,
        "config": str(config_file),
        "listed": bool(listed),
        "used_model": use_model,
    }

    data = {
        **info,
        "model": model if use_model else None,
        "already_in_your_list": {c["name"]: owner[c["name"].lower()] for c in listed},
        "suggested_applications": suggested,
        "candidates": rows,
        "model_names_not_in_candidates": invented,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8")
    summary.write_text(summary_text(info, rows, suggested), encoding="utf-8")

    for application, entry in suggested.items():
        print(f"  {application}: {', '.join(entry['keywords'])}")

    for problem in problems:
        print(f"WARNING: {problem}")

    print(f"Summary: {summary}")
    print(f"Data: {out}")


def main(argv=None):

    parser = argparse.ArgumentParser(description="Application list of the reference tests")
    commands = parser.add_subparsers(dest="command", required=True)

    draft_parser = commands.add_parser("draft", help="write the summary of candidate applications")
    draft_parser.add_argument("--tests", type=Path, required=True)
    draft_parser.add_argument("--config", type=Path, default=CONFIG_FILE)
    draft_parser.add_argument("--summary", type=Path, default=SUMMARY_FILE)
    draft_parser.add_argument("--out", type=Path, default=DRAFT_FILE)
    draft_parser.add_argument("--min-tests", type=int, default=MIN_TESTS)
    draft_parser.add_argument("--max-candidates", type=int, default=MAX_CANDIDATES)
    draft_parser.add_argument("--no-model", action="store_true", help="list the candidates only")
    draft_parser.add_argument("--model", default=MODEL)

    check_parser = commands.add_parser("check", help="what the application list matches")
    check_parser.add_argument("--tests", type=Path, required=True)
    check_parser.add_argument("--config", type=Path, default=CONFIG_FILE)

    args = parser.parse_args(argv)

    if args.command == "draft":
        draft(args.tests, args.out, args.summary, args.config, args.min_tests,
              not args.no_model, args.model, args.max_candidates)
    else:
        check(args.tests, args.config)


if __name__ == "__main__":
    main()
