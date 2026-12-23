"""
Duplicate and overlapping tests (4.4.5).

Every pair of test cases is compared on its steps (and expected results);
the objective is only reported, as tests often share one.

    exact       the same steps and expected results (case and spacing ignored)
    same_flow   the same steps once data values (||...|| and quoted values)
                are left out: one flow with different data - merge into one
                data-driven test
    near        near duplicates by word overlap (the pipeline's workbook
                reader rule, agent/reference/reader/reference_reader.py:
                90% or more, never across "is" / "is not")
    same_intent one test's words are (nearly) all in the other's - the same
                journey written longer or shorter - and they share an
                objective or an expected result (test data alone is not
                enough: two journeys may sign in with the same user)
    overlap     at least MIN_SHARED identical steps, or the same first
                MIN_SHARED steps: a shared opening to make one keyword

Each pair says how many steps are identical in all ("20 of 33"), not only
the opening. Tests sharing one objective are listed too, with the ones whose
steps never mention its words ("objective probably copied"). Secrets written
in steps are masked (testcases.mask_step).

At scale (thousands of tests) only candidate pairs are compared, and none a
rule could report is left out:
    exact, same flow    tests with the same steps (or flow) in one bucket
    same intent, near   a test whose words are SAME_INTENT contained in another
                        shares one of its rarest len - ceil(SAME_INTENT * len) + 1
                        words with it (the reader gives its near pairs itself)
    shared steps        MIN_SHARED steps in common cannot all be among a test's
                        MIN_SHARED - 1 commonest steps: its other steps are looked up
An opening (the first MIN_SHARED steps) more than OPENING_GROUP tests share is
reported once as a group ("openings") instead of as every pair of those tests;
otherwise the result is the one comparing every pair gives (on the 4,492
reference tests: 14 s instead of 266 s, 7 pairs inside opening groups). Steps
more than STEP_CAP tests use are listed too ("common_steps"), for information.
A test with no steps is listed once ("no_steps"), not paired with every other
test with none. Test files are read again only when they
changed, and the whole result is kept until a test file changes. The pairs carry
no steps: pair(a, b) gives them when a pair is opened.

Usage:
    dupes = Duplicates(paths, commands)
    dupes.find()                        # pairs, counts, objectives, openings, common steps
    dupes.pair("Logged_in", "western_boots")   # both step lists, shared steps marked
"""

import hashlib
import math
import re
from pathlib import Path

from qeip.commands import load_pipeline_module
from qeip.config import read_json
from qeip.testcases import STEP_VALUE, mask_step

MIN_SHARED = 3
STEP_CAP = 50               # a step more tests use is listed as a common step
OPENING_GROUP = 10          # an opening more tests share is one group, not every pair of them
SAME_INTENT = 0.85          # the share of the shorter test's words found in the other
DIFFERENT = 0.5             # under this share of words in common, two tests are different journeys
STEM = 5                    # words compared by their first letters: "returns" / "returning"
QUOTED_VALUE = re.compile(r"\"[^\"]*\"|“[^”]*”")
# Words any objective may use: they say nothing about what a test is for.
GENERIC_WORDS = {"user", "users", "verify", "verifies", "perform", "check", "checks", "test", "tests",
                 "application", "app", "website", "site", "page", "open", "able", "can", "should", "successfully"}


class Duplicates:
    def __init__(self, paths, commands):
        self.paths = paths
        self.commands = commands
        self._parsed = {}           # file -> ((mtime, size), case): files read again only when changed
        self._result = (None, None, None)   # (signature, result, cases by name)

    def _modules(self):
        fmt = load_pipeline_module(self.paths.src / "test_case_format.py")
        reader = load_pipeline_module(self.paths.agent / "reference" / "reader" / "reference_reader.py")
        return fmt, reader

    def _tests(self, names=None):
        """[(test, (mtime, size))] of the test files to compare."""
        out = []
        for t in self.commands.test_cases():
            if names is not None and t["name"] not in names:
                continue
            try:
                st = Path(t["file"]).stat()
            except OSError:
                continue
            out.append((t, (st.st_mtime_ns, st.st_size)))
        return out

    def _cases(self, fmt, tests):
        cases = []
        for t, stamp in tests:
            key = str(t["file"])
            cached = self._parsed.get(key)
            if cached and cached[0] == stamp:
                case = cached[1]
            else:
                case = read_json(t["file"], {}) or {}
                self._parsed[key] = (stamp, case)
            if not isinstance(case, dict):
                continue
            steps = [fmt.step_text(s) for s in case.get("steps") or []]
            expected = [str(e) for e in case.get("expected_results") or [] if str(e).strip()]
            data = {m.group(0).strip("|\"“”").lower() for s in steps for m in STEP_VALUE.finditer(s)}
            cases.append({"name": t["name"], "file": self.paths.rel(t["file"]),
                          "objective": str(case.get("objective") or ""), "steps": steps, "expected": expected,
                          "data": {d for d in data if d}})
        return cases

    def find(self, names=None):
        """names: compare only these tests (the selected application's); None: every test.
        The result is kept until a compared test file changes."""
        tests = self._tests(names)
        signature = (tuple(sorted((t["name"], str(t["file"]), stamp) for t, stamp in tests)),)
        if self._result[0] == signature:
            return dict(self._result[1])
        result, by_name = self._find(tests)
        self._result = (signature, result, by_name)
        return dict(result)

    def pair(self, a, b, names=None):
        """Both tests' steps (secrets masked), the steps they share marked: {"a", "b", "steps_a", "steps_b"}."""
        self.find(names)
        by_name = self._result[2] or {}
        if a not in by_name or b not in by_name:
            raise KeyError(a if a not in by_name else b)
        x, y = by_name[a], by_name[b]
        shared = _shared_steps(x["norm_steps"], y["norm_steps"])
        return {"a": a, "b": b, "steps_a": _marked(x, shared), "steps_b": _marked(y, shared)}

    def _find(self, tests):
        fmt, reader = self._modules()
        opening, closing = fmt.data_markers()
        cases = self._cases(fmt, tests)
        norm = lambda s: " ".join(str(s).lower().split())

        def flow(step):
            text = QUOTED_VALUE.sub(" <value> ", step)
            if opening and closing:
                text = re.sub(re.escape(opening) + r".*?" + re.escape(closing), " <value> ", text)
            return norm(text)

        for c in cases:
            c["norm_steps"] = [norm(s) for s in c["steps"]]
            c["flow"] = [flow(s) for s in c["steps"]]
            c["text"] = "\n".join(c["steps"] + c["expected"])

        # The reader's near-duplicate rule, on the steps and expected results.
        records = [{"id": c["name"], "text": c["text"], "duplicate_of": None,
                    "text_hash": hashlib.sha256(norm(c["text"]).encode("utf-8")).hexdigest()} for c in cases]
        reader.mark_duplicates(records)
        near = {r["id"]: (r["duplicate_of"], r.get("duplicate_score")) for r in records if r["duplicate_of"]}
        word_sets = {c["name"]: {w for w in reader.words(c["text"]) if w not in reader.STOPWORDS and len(w) > 1}
                     for c in cases}

        candidates, common_steps, openings = _candidates(cases, word_sets, near)
        pairs = []
        for i, j in sorted(candidates):
            pair = self._compare(cases[i], cases[j], near, word_sets)
            if pair:
                pairs.append(pair)
        rank = {"exact": 0, "same_flow": 1, "near": 2, "same_intent": 3, "overlap": 4}
        pairs.sort(key=lambda p: (rank[p["kind"]], -p["score"]))
        counts = {}
        for p in pairs:
            counts[p["kind"]] = counts.get(p["kind"], 0) + 1
        result = {"tests": len(cases), "pairs": pairs, "counts": counts, "min_shared": MIN_SHARED,
                  "near_threshold": getattr(reader, "NEAR_DUPLICATE", 0.9), "same_intent": SAME_INTENT,
                  "compared": len(candidates), "all_pairs": len(cases) * (len(cases) - 1) // 2,
                  "no_steps": sorted(c["name"] for c in cases if not c["norm_steps"]),
                  "step_cap": STEP_CAP, "opening_group": OPENING_GROUP,
                  "common_steps": [{"step": mask_step(cases[i]["steps"][k]), "tests": n} for i, k, n in common_steps],
                  "openings": [{"steps": [mask_step(s) for s in cases[members[0]]["steps"][:MIN_SHARED]],
                                "tests": sorted(cases[m]["name"] for m in members)} for members in openings],
                  "objectives": self._objectives(cases, reader, word_sets)}
        return result, {c["name"]: c for c in cases}

    @staticmethod
    def _objectives(cases, reader, word_sets):
        """
        Objectives two or more tests share: [{"objective", "tests": [{"name", "copied", "missing"}]}].
        copied: its steps are unlike every other test's with the objective (under DIFFERENT of its
        words in common) and they use fewer of the objective's own words than the test that uses
        the most - the objective was probably copied from that test. Words are compared by their
        start (STEM letters: "returns", "returning"), generic ones (GENERIC_WORDS) left out.
        alike: the largest share of words in common with another test of the group.
        """
        stem = lambda w: w[:STEM]
        groups = {}
        for c in cases:
            key = " ".join(c["objective"].lower().split())
            if key:
                groups.setdefault(key, []).append(c)
        out = []
        for members in groups.values():
            if len(members) < 2:
                continue
            words = {w for w in reader.words(members[0]["objective"])
                     if w not in reader.STOPWORDS and w not in GENERIC_WORDS and len(w) > 1}
            stems = {stem(w) for w in words}

            def uses(c):
                return stems & {stem(w) for w in word_sets[c["name"]]}

            def alike(c, other):
                a, b = word_sets[c["name"]], word_sets[other["name"]]
                return len(a & b) / min(len(a), len(b)) if a and b else 0.0
            best = max(len(uses(c)) for c in members)
            tests = []
            for c in members:
                near = max(alike(c, o) for o in members if o is not c)
                used = uses(c)
                tests.append({"name": c["name"], "alike": round(near, 2), "uses": len(used), "of": len(stems),
                              "copied": bool(stems) and near < DIFFERENT and len(used) < best,
                              "missing": sorted(w for w in words if stem(w) not in used)})
            out.append({"objective": members[0]["objective"], "words": sorted(words), "tests": tests})
        out.sort(key=lambda g: (-sum(t["copied"] for t in g["tests"]), -len(g["tests"])))
        return out

    def _compare(self, a, b, near, word_sets):
        if not a["norm_steps"] or not b["norm_steps"]:
            return None                 # a test with no steps is listed once ("no_steps"), not in every pair
        same_steps = a["norm_steps"] == b["norm_steps"]
        shared = _shared_steps(a["norm_steps"], b["norm_steps"])
        prefix = 0
        for x, y in zip(a["norm_steps"], b["norm_steps"]):
            if x != y:
                break
            prefix += 1
        wa, wb = word_sets[a["name"]], word_sets[b["name"]]
        union = wa | wb
        score = round(len(wa & wb) / len(union), 3) if union else 1.0
        contained = round(len(wa & wb) / min(len(wa), len(wb)), 3) if wa and wb else 0.0
        same_objective = a["objective"].strip().lower() == b["objective"].strip().lower() and bool(a["objective"])
        shared_expected = {e.lower() for e in a["expected"]} & {e.lower() for e in b["expected"]}
        shared_data = a["data"] & b["data"]
        intent = [why for why, on in (("the same objective", same_objective),
                                      ("the same expected result", shared_expected),
                                      ("the same test data", shared_data)) if on]
        if same_steps and [e.lower() for e in a["expected"]] == [e.lower() for e in b["expected"]]:
            kind, why = "exact", "the same steps and expected results"
            suggestion = "Same in every step and result: keep one, or merge them."
        elif a["flow"] == b["flow"] and a["flow"]:
            kind, why = "same_flow", "the same steps; only data values differ"
            suggestion = "Same steps, different values: keep both, or merge them as one test with a data set each."
        elif near.get(b["name"], (None,))[0] == a["name"] or near.get(a["name"], (None,))[0] == b["name"]:
            kind, why = "near", f"{int(score * 100)}% of their words are the same"
            suggestion = "Mostly the same words: keep both, keep one, or merge them."
        elif contained >= SAME_INTENT and (same_objective or shared_expected):
            short, long = (a, b) if len(wa) <= len(wb) else (b, a)
            kind = "same_intent"
            shares = ", ".join(intent[:-1]) + (" and " if len(intent) > 1 else "") + intent[-1]
            why = f"{int(contained * 100)}% of {short['name']}'s words are in {long['name']}, with {shares}"
            suggestion = f"{long['name']} probably covers {short['name']}: keep one, keep both, or merge them."
        elif len(shared) >= MIN_SHARED or prefix >= MIN_SHARED:
            kind = "overlap"
            why = (f"the same first {prefix} steps" if prefix >= MIN_SHARED
                   else f"{len(shared)} identical steps")
            suggestion = (f"Steps 1-{prefix} are the same in both; the rest differs: likely two tests, keep both."
                          if prefix >= MIN_SHARED else "Some steps are identical; the rest differs: likely two tests, keep both.")
        else:
            return None
        if len(shared) > prefix:
            why += f" · {len(shared)} of {len(a['steps'])} / {len(b['steps'])} steps identical in all"
        return {"a": a["name"], "b": b["name"], "kind": kind, "why": why, "suggestion": suggestion,
                "score": score, "contained": contained, "shared_steps": len(shared), "common_prefix": prefix,
                "steps": [len(a["steps"]), len(b["steps"])], "same_objective": same_objective}


def _candidates(cases, word_sets, near):
    """
    The pairs (i, j), i < j, a rule may report (see the module docstring), the common steps
    [(case index, step index, tests using it)] and the openings shared by more than OPENING_GROUP
    tests [[case indexes]].
    """
    found = set()

    def add(i, j):
        if i != j:
            found.add((min(i, j), max(i, j)))

    def buckets(key_of, limit=None):
        groups = {}
        for i, c in enumerate(cases):
            key = key_of(c)
            if key is not None:
                groups.setdefault(key, []).append(i)
        big = []
        for members in groups.values():
            if limit and len(members) > limit:
                big.append(members)
                continue
            for x, i in enumerate(members):
                for j in members[x + 1:]:
                    add(i, j)
        return big

    # exact and same flow: the same steps, the same flow
    buckets(lambda c: tuple(c["norm_steps"]) or None)
    buckets(lambda c: tuple(c["flow"]) or None)
    # the same opening; one shared by many tests is a group
    openings = buckets(lambda c: tuple(c["norm_steps"][:MIN_SHARED]) if len(c["norm_steps"]) >= MIN_SHARED else None,
                       OPENING_GROUP)

    # same intent (and near): a share of words in common needs one of the rarest words in common
    names = [c["name"] for c in cases]
    word_index, frequency = {}, {}
    for i, name in enumerate(names):
        for w in word_sets[name]:
            word_index.setdefault(w, []).append(i)
            frequency[w] = frequency.get(w, 0) + 1
    for i, name in enumerate(names):
        own = sorted(word_sets[name], key=lambda w: (frequency[w], w))
        for w in own[:len(own) - math.ceil(SAME_INTENT * len(own)) + 1]:
            for j in word_index[w]:
                add(i, j)
    position = {name: i for i, name in enumerate(names)}
    for name, (other, _) in near.items():
        if other in position:
            add(position[name], position[other])

    # shared steps: MIN_SHARED steps in common are not all among a test's commonest
    step_index = {}
    for i, c in enumerate(cases):
        for step in set(c["norm_steps"]):
            step_index.setdefault(step, []).append(i)
    for i, c in enumerate(cases):
        own = sorted(set(c["norm_steps"]), key=lambda s: (len(step_index[s]), s))
        for step in own[:len(own) - MIN_SHARED + 1]:
            for j in step_index[step]:
                add(i, j)
    common = {s for s, users in step_index.items() if len(users) > STEP_CAP}
    common_steps = []
    for step in sorted(common, key=lambda s: -len(step_index[s]))[:20]:
        i = step_index[step][0]
        common_steps.append((i, cases[i]["norm_steps"].index(step), len(step_index[step])))
    return found, common_steps, openings


def _shared_steps(x, y):
    """Identical steps (as written, case and spacing ignored) in both, each counted once."""
    remaining = list(y)
    shared = []
    for step in x:
        if step in remaining:
            remaining.remove(step)
            shared.append(step)
    return shared


def _marked(case, shared):
    pool = list(shared)
    out = []
    for text, n in zip(case["steps"], case["norm_steps"]):
        same = n in pool
        if same:
            pool.remove(n)
        out.append({"text": mask_step(text), "shared": same})
    return out
