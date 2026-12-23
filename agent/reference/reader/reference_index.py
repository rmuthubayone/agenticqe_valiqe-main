"""
Reference index: retrieval over the reference test cases read by
reference_reader.py - the "R" of the test case generator's RAG.

Two rankings, merged by reciprocal rank fusion (RRF):
  - keywords: BM25 over the test's words (exact terms: "INR", "Save &
    Continue");
  - meaning: cosine similarity of local embeddings (Ollama,
    EMBED_MODEL) - finds the same functionality in other words
    ("basket" / "cart", "sign in" / "log in").
Similarity only ranks candidates; it is never evidence that a test
fits a page (the generator's checker decides that).

Embeddings are cached per text (embeddings.jsonl), so a rebuild only
embeds new or changed tests. Exact and near duplicates are not indexed.

Page queries (--scan): a recorder scan, pruned scan or merged elements
file is split into its sections (section label / heading); each
section's controls become one query ("Country selector: INDIA/INR
dropdown; Save & Continue link"). The result lists the best tests per
section, every matched test with the sections it matched, and the
sections no test matches (gaps for the generator).

Page filter (reference_pages.py): a page query only ranks tests whose
main page is the scan's page - known by the scan's label, title and
URL, or by its content fitting the steps tests write on a page. A scan
whose page is not found is not filtered (said in the output);
--no-page-filter turns the filter off.

Usage:
    python agent\\reference\\reader\\reference_index.py build
    python agent\\reference\\reader\\reference_index.py query --text "change the shipping country"
    python agent\\reference\\reader\\reference_index.py query --scan agent\\generated\\pages\\Home\\5.pruned.json
"""

import argparse
import hashlib
import json
import math
import operator
import re
import sys
import time
from collections import Counter
from pathlib import Path

import local_model
import reference_pages


REFERENCE_DIR = Path(__file__).resolve().parent.parent
INDEX_DIR = REFERENCE_DIR / "index"
TESTS_FILE = INDEX_DIR / "tests.jsonl"
# Next to the tests file indexed.
EMBEDDINGS_NAME = "embeddings.jsonl"
META_NAME = "index_meta.json"

# The pipeline code (read only): the pruner normalizes raw recorder scans.
PIPELINE_SRC = REFERENCE_DIR.parent / "src"

EMBED_MODEL = local_model.embed_model_name()      # the model config's local.embed_model
EMBED_BATCH = 32

# Task prefixes some embedding models are trained with.
EMBED_PREFIXES = {
    "nomic-embed-text": ("search_document: ", "search_query: "),
}

# Text embedded per test (the model's context is long, the meaning is
# in the first part: title and steps).
MAX_DOCUMENT_CHARS = 2000

BM25_K1 = 1.5
BM25_B = 0.75
RRF_K = 60

# Cosine similarity from which a test counts as matching a section
# (nomic-embed-text: related texts ~0.6-0.8, unrelated ~0.3-0.5).
# Calibrated 2026-10-08 on 99 page-query results marked right / wrong
# (index/full/pages_review.json): precision stays 66-75% at every
# threshold from 0.6 to 0.75 while recall falls from 100% to 21%, so the
# score does not tell right from wrong - 0.6 keeps every right one.
MIN_RELEVANT = 0.6

# A test whose title names another page (one of the corpus' page names
# used by at least this many tests) and not the scan's page is about that
# other page ("[AI - PLP: Category Filter] ..." for the home page). On the
# marked results: precision 68% -> 76%, recall 88%.
TITLE_PAGE_MIN_TESTS = 50

DEFAULT_K = 5
MAX_QUERY_ITEMS = 40
MAX_LABEL_CHARS = 60

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in",
    "is", "it", "of", "on", "or", "should", "that", "the", "then", "to",
    "with",
}

# Element kind words, from role then tag.
ROLE_KINDS = {
    "button": "button", "link": "link", "textbox": "field",
    "searchbox": "search field", "combobox": "dropdown", "listbox": "list",
    "option": "option", "checkbox": "checkbox", "radio": "radio",
    "switch": "switch", "tab": "tab", "menuitem": "menu item",
    "dialog": "popup", "alertdialog": "popup", "heading": "heading",
    "img": "image", "slider": "slider",
}
TAG_KINDS = {
    "a": "link", "button": "button", "input": "field", "textarea": "field",
    "select": "dropdown", "img": "image", "h1": "heading", "h2": "heading",
    "h3": "heading", "h4": "heading",
}

# Icon font characters (private use area) carry no words.
PRIVATE_USE = re.compile("[-]")


# ============================================================
# Text
# ============================================================

def tokens(text):
    return [
        word for word in re.findall(r"[a-z0-9]+", str(text or "").lower())
        if word not in STOPWORDS
    ]


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def document_text(record):
    lines = [record["title"], record.get("description", "")]
    lines += [step["text"] for step in record["steps"]]
    lines += [step["expected"] for step in record["steps"] if step["expected"]]
    lines += record["expected"]

    return "\n".join(line for line in lines if line)[:MAX_DOCUMENT_CHARS]


def load_records(path=TESTS_FILE):
    with open(path, encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


# ============================================================
# Embeddings
# ============================================================

def embed(texts, model, query=False):
    """
    Unit-length vectors of the texts (Ollama /api/embed, in batches).
    """

    document_prefix, query_prefix = EMBED_PREFIXES.get(model, ("", ""))
    prefix = query_prefix if query else document_prefix
    vectors = []

    for start in range(0, len(texts), EMBED_BATCH):
        batch = [prefix + text for text in texts[start:start + EMBED_BATCH]]
        answer = local_model.embed({"model": model, "input": batch}, "reference_index")
        vectors.extend(unit(vector) for vector in answer["embeddings"])

    return vectors


def unit(vector):
    length = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / length for x in vector]


def cosine(a, b):
    # Both unit length.
    return sum(map(operator.mul, a, b))


def load_embedding_cache(path):
    cache = {}

    if path.exists():
        with open(path, encoding="utf-8") as file:
            for line in file:
                if line.strip():
                    entry = json.loads(line)
                    cache[entry["key"]] = entry["vector"]

    return cache


def embedding_key(model, text):
    return text_hash(f"{model}\n{text}")


# ============================================================
# Keyword ranking (BM25)
# ============================================================

class BM25:

    def __init__(self, documents):
        self.lengths = [len(document) for document in documents]
        self.average = (sum(self.lengths) / len(self.lengths)) if documents else 0
        self.postings = {}

        for index, document in enumerate(documents):
            for word, count in Counter(document).items():
                self.postings.setdefault(word, []).append((index, count))

        total = len(documents)
        self.idf = {
            word: math.log(1 + (total - len(posting) + 0.5) / (len(posting) + 0.5))
            for word, posting in self.postings.items()
        }

    def scores(self, query_words):
        scores = {}

        for word in set(query_words):
            for index, count in self.postings.get(word, []):
                norm = BM25_K1 * (1 - BM25_B + BM25_B * self.lengths[index] / self.average)
                scores[index] = scores.get(index, 0.0) + (
                    self.idf[word] * count * (BM25_K1 + 1) / (count + norm)
                )

        return scores


# ============================================================
# Index
# ============================================================

class ReferenceIndex:

    def __init__(self, records, vectors=None, model=EMBED_MODEL):
        self.records = records
        self.all_records = records
        self.words = [tokens(document_text(record)) for record in records]
        self.bm25 = BM25(self.words)
        self.vectors = vectors
        self.model = model
        self.duplicates = Counter()

    @classmethod
    def load(cls, tests_file=TESTS_FILE, model=EMBED_MODEL, use_embeddings=True):
        records = load_records(tests_file)

        # Tests files read before page segments existed.
        if any("main_page" not in record for record in records):
            reference_pages.add_pages(records)

        duplicates = Counter(r["duplicate_of"] for r in records if r.get("duplicate_of"))
        originals = [r for r in records if not r.get("duplicate_of")]
        vectors = None

        if use_embeddings:
            cache = load_embedding_cache(Path(tests_file).with_name(EMBEDDINGS_NAME))
            keys = [embedding_key(model, document_text(r)) for r in originals]

            if all(key in cache for key in keys):
                vectors = [cache[key] for key in keys]
            else:
                print("WARNING: embeddings missing or stale - run 'build'; keyword ranking only")

        index = cls(originals, vectors, model)
        index.duplicates = duplicates
        index.all_records = records

        return index

    def search(self, text, k=DEFAULT_K, query_vector=None, allowed=None):
        """
        Top k tests for a query: [{"id", "title", "score", "bm25",
        "cosine", "matched_words", "source"}], best first. allowed: the
        record indexes to rank (None: all).
        """

        query_words = tokens(text)
        keyword = self.bm25.scores(query_words)

        if allowed is not None:
            keyword = {i: score for i, score in keyword.items() if i in allowed}
        keyword_rank = {
            index: rank for rank, index in enumerate(
                sorted(keyword, key=lambda i: -keyword[i])
            )
        }

        similarity = {}

        if self.vectors is not None:
            if query_vector is None:
                query_vector = embed([text], self.model, query=True)[0]

            similarity = {
                index: cosine(query_vector, vector)
                for index, vector in enumerate(self.vectors)
                if allowed is None or index in allowed
            }

        meaning_rank = {
            index: rank for rank, index in enumerate(
                sorted(similarity, key=lambda i: -similarity[i])
            )
        }

        fused = {}

        for ranks in (keyword_rank, meaning_rank):
            for index, rank in ranks.items():
                fused[index] = fused.get(index, 0.0) + 1.0 / (RRF_K + rank + 1)

        query_set = set(query_words)
        results = []

        for index in sorted(fused, key=lambda i: (-fused[i], i))[:k]:
            record = self.records[index]
            results.append({
                "id": record["id"],
                "title": record["title"],
                "score": round(fused[index], 5),
                "bm25": round(keyword.get(index, 0.0), 3),
                "cosine": round(similarity[index], 3) if similarity else None,
                "matched_words": sorted(query_set & set(self.words[index])),
                "duplicates": self.duplicates.get(record["id"], 0),
                "main_page": record.get("main_page"),
                "source": record["source"],
            })

        return results


def build(tests_file=TESTS_FILE, model=EMBED_MODEL):
    """
    Embeds the tests not yet in the cache; drops cache entries no test
    uses any more.
    """

    started = time.time()
    records = [r for r in load_records(tests_file) if not r.get("duplicate_of")]
    embeddings_file = Path(tests_file).with_name(EMBEDDINGS_NAME)
    cache = load_embedding_cache(embeddings_file)
    texts = [document_text(record) for record in records]
    keys = [embedding_key(model, text) for text in texts]
    missing = [i for i, key in enumerate(keys) if key not in cache]

    print(f"Tests: {len(records)} unique, {len(records) - len(missing)} embeddings reused, "
          f"{len(missing)} to embed with {model}")

    for start in range(0, len(missing), EMBED_BATCH * 4):
        chunk = missing[start:start + EMBED_BATCH * 4]

        for index, vector in zip(chunk, embed([texts[i] for i in chunk], model)):
            cache[keys[index]] = vector

        print(f"  embedded {min(start + len(chunk), len(missing))}/{len(missing)}")

    # Only the current tests' vectors are kept.
    with open(embeddings_file, "w", encoding="utf-8") as file:
        for key in dict.fromkeys(keys):
            file.write(json.dumps({
                "key": key,
                "vector": [round(x, 6) for x in cache[key]],
            }) + "\n")

    meta = {
        "model": model,
        "tests_file": str(tests_file),
        "tests_sha256": text_hash(Path(tests_file).read_text(encoding="utf-8")),
        "indexed": len(records),
        "embedded_now": len(missing),
        "seconds": round(time.time() - started, 1),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    embeddings_file.with_name(META_NAME).write_text(json.dumps(meta, indent=4), encoding="utf-8")

    print(f"Index: {embeddings_file} ({meta['seconds']}s)")


# ============================================================
# Page queries
# ============================================================

def load_page_elements(path):
    """
    (page info, elements in the pruner's shape) of a recorder scan,
    pruned scan or merged elements file.
    """

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    elements = data.get("elements", []) if isinstance(data, dict) else data
    meta = data.get("meta") or (data.get("metadata") or {}).get("scan_meta") or {}

    # Raw recorder scan ({key, element}): normalize and prune it as the
    # pipeline does.
    if elements and "element" in elements[0] and "tag" not in elements[0]:
        sys.path.insert(0, str(PIPELINE_SRC))
        import dom_pruner

        raw = dom_pruner.extract_elements(data)
        elements = dom_pruner.prune([dom_pruner.normalize_element(e) for e in raw])[0]

    if not meta and isinstance(data, dict):
        sources = (data.get("metadata") or {}).get("sources") or []
        meta = sources[0] if sources else {}

    return {"title": meta.get("title", ""), "url": meta.get("url", ""), "page": meta.get("page", "")}, elements


def element_kind(element):
    role = str(element.get("role") or "").lower()
    tag = str(element.get("tag") or "").lower()

    return ROLE_KINDS.get(role) or TAG_KINDS.get(tag) or ""


def element_label(element):
    for field in ("accessible_name", "text", "placeholder", "title"):
        label = " ".join(PRIVATE_USE.sub(" ", str(element.get(field) or "")).split())

        if label:
            return label[:MAX_LABEL_CHARS]

    return ""


def section_name(element):
    section = element.get("section") or {}

    if isinstance(section, dict):
        return str(section.get("label") or section.get("heading") or section.get("role") or "page")

    return "page"


def page_queries(info, elements):
    """
    [(section, query text)]: each section's labelled controls, in page
    order, without repeats.
    """

    sections = {}

    for element in elements:
        label = element_label(element)

        if not label:
            continue

        item = f"{label} {element_kind(element)}".strip()
        items = sections.setdefault(section_name(element), [])

        if item not in items and len(items) < MAX_QUERY_ITEMS:
            items.append(item)

    title = info.get("title") or info.get("page") or ""

    return [
        (name, f"{title} - {name}: " + "; ".join(items))
        for name, items in sections.items()
    ]


def page_filter(index, info, elements):
    """
    (scan pages, allowed record indexes or None when not filtered).
    """

    page_names = {
        segment["page"]
        for record in index.all_records
        for segment in record.get("pages", [])
        if segment["page"] and segment["page"] != reference_pages.LANDING
    }
    profiles = reference_pages.PageProfiles(index.all_records)
    pages = reference_pages.scan_page_names(info, elements, page_names, profiles)

    if not pages["pages"]:
        return pages, None

    wanted = set(pages["pages"])
    counts = Counter(
        segment["page"]
        for record in index.all_records
        for segment in record.get("pages", [])
        if segment["page"] and segment["page"] != reference_pages.LANDING
    )
    common = {name for name, count in counts.items() if count >= TITLE_PAGE_MIN_TESTS}
    allowed = {
        i for i, record in enumerate(index.records)
        if record.get("main_page") in wanted and not about_another_page(record.get("title"), common, wanted)
    }

    return pages, allowed


def about_another_page(title, page_names, wanted):
    """Whether the title names one of page_names other than the wanted pages, and none of them."""

    text = str(title or "").lower()
    named = {name for name in page_names if re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", text)}
    return bool(named - wanted) and not named & wanted


def query_page(index, path, k=DEFAULT_K, min_relevant=MIN_RELEVANT, page_filter_on=True):
    info, elements = load_page_elements(path)
    queries = page_queries(info, elements)
    pages, allowed = page_filter(index, info, elements) if page_filter_on else (None, None)
    vectors = (
        embed([text for _, text in queries], index.model, query=True)
        if index.vectors is not None and queries else [None] * len(queries)
    )

    sections = []
    tests = {}

    for (name, text), vector in zip(queries, vectors):
        results = index.search(text, k, query_vector=vector, allowed=allowed)
        relevant = [
            r for r in results
            if r["cosine"] is None or r["cosine"] >= min_relevant
        ]
        sections.append({
            "section": name,
            "query": text,
            "results": results,
            "covered": bool(relevant),
        })

        for result in relevant:
            entry = tests.setdefault(result["id"], {
                "id": result["id"],
                "title": result["title"],
                "best_cosine": result["cosine"],
                "sections": [],
                "source": result["source"],
            })
            entry["sections"].append(name)

            if result["cosine"] is not None:
                entry["best_cosine"] = max(entry["best_cosine"] or 0, result["cosine"])

    return {
        "page": info,
        "file": str(path),
        "elements": len(elements),
        "min_relevant": min_relevant,
        "scan_pages": pages,
        "filtered": allowed is not None,
        "candidates": len(allowed) if allowed is not None else len(index.records),
        "tests": sorted(tests.values(), key=lambda t: -(t["best_cosine"] or 0)),
        "uncovered_sections": [s["section"] for s in sections if not s["covered"]],
        "sections": sections,
    }


# ============================================================
# Entry
# ============================================================

def main(argv=None):

    parser = argparse.ArgumentParser(description="Reference test case index")
    commands = parser.add_subparsers(dest="command", required=True)

    build_parser = commands.add_parser("build", help="embed the reference tests")
    build_parser.add_argument("--tests", type=Path, default=TESTS_FILE)
    build_parser.add_argument("--model", default=EMBED_MODEL)

    query_parser = commands.add_parser("query", help="find reference tests")
    target = query_parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--text")
    target.add_argument("--scan", type=Path, help="recorder scan, pruned scan or merged elements")
    query_parser.add_argument("--tests", type=Path, default=TESTS_FILE)
    query_parser.add_argument("--model", default=EMBED_MODEL)
    query_parser.add_argument("--k", type=int, default=DEFAULT_K)
    query_parser.add_argument("--min-relevant", type=float, default=MIN_RELEVANT)
    query_parser.add_argument("--keywords-only", action="store_true")
    query_parser.add_argument("--no-page-filter", action="store_true")
    query_parser.add_argument("--out", type=Path)

    args = parser.parse_args(argv)

    if args.command == "build":
        build(args.tests, args.model)
        return

    index = ReferenceIndex.load(args.tests, args.model, not args.keywords_only)

    if args.text:
        result = {"query": args.text, "results": index.search(args.text, args.k)}

        for item in result["results"]:
            print(
                f"  {item['score']:.4f}  cos {item['cosine']}  bm25 {item['bm25']:>6}  "
                f"{item['title'][:60]}  {item['matched_words']}"
            )
    else:
        result = query_page(index, args.scan, args.k, args.min_relevant, not args.no_page_filter)
        print(f"Page: {result['page']}  ({result['elements']} elements, "
              f"{len(result['sections'])} sections)")
        pages = result["scan_pages"]

        if pages is None:
            print("Page filter: off")
        elif result["filtered"]:
            print(f"Page filter: {pages['pages']} (by name {pages['by_name']}, by content {pages['by_content']}) "
                  f"-> {result['candidates']} of {len(index.records)} tests")
        else:
            print(f"Page filter: page not found (content fits {pages['top_fits'][:3]}) - all tests ranked")

        for test in result["tests"]:
            print(f"  {test['best_cosine']}  {test['title'][:60]}  <- {', '.join(test['sections'][:4])}")

        print(f"Sections without a matching test: {result['uncovered_sections']}")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=4, ensure_ascii=False), encoding="utf-8")
        print(f"Output: {args.out}")


if __name__ == "__main__":
    main()
