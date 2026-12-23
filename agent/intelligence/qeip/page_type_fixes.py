"""
NEW-217: page-type corrections said on the Application map, and the crawl's page types worked out again at once.

A person selects two screens on the map and says they are not one type, or are one type (or, on one screen, that it
is a type of its own). That is saved as a line of the application's crawl settings - site.page_types.not_one_type /
one_type, the corrections the Crawl settings screen edits, with its checks (apps.save_config) - and the next crawl
learns from them (agent/src/page_types.py). The crawl that is there is grouped again at once from what it stored, by
the pipeline's type_corrections.retype in a process of its own (the portal never loads the crawl pipeline), and the
result is kept in the portal's own data, by project (data/by_project/<project>/page_types/): a crawl folder is never
written. The map's pages, page list and KPIs (app_data), the crawl graph and a build (QE_CORRECTED_TYPES) read it
through type_corrections.load, which holds it only for the crawl it was made from while that crawl is unchanged. When
the crawl changes (a page crawled, its folders named again, a page crawled differently) the types are worked out again
from the corrections kept with them, their pairs of URL templates (type_corrections.rework, NEW-234), in that process
too, and kept in their place: the corrections outlive such changes.

Usage:
    fixes = PageTypeFixes(paths, apps); fixes.say(app, src, entries, ["/a", "/b"], "apart"); fixes.kept(folder)
"""

import hashlib
import json
import re
import subprocess
import threading
from pathlib import Path

from qeip.config import write_json
from qeip.projects import AppRecords

# What a person says of the screens they selected -> the crawl settings list it is saved to, and how many screens
SAYINGS = {"apart": ("not_one_type", 2), "together": ("one_type", 2), "own": ("not_one_type", 1)}
KEYS = {key: f"site.page_types.{key}" for key in ("not_one_type", "one_type")}
WAIT_S = 30           # a request waits this long for the types worked out again; a larger crawl finishes after it
REWORK_WAIT_S = 5     # a reader waits this long for kept types worked out again for a changed crawl (NEW-234)
RETYPE_TIMEOUT_S = 1800

# argv: the pipeline's folder, the crawl, and the application's crawl settings - or "--kept" and the kept file: the
# kept types worked out again from the corrections kept with them (type_corrections.rework, NEW-234)
RETYPE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import type_corrections
if sys.argv[3] == "--kept":
    result = type_corrections.rework(sys.argv[2], sys.argv[4])
else:
    from crawl_pages import load_config
    result = type_corrections.retype(sys.argv[2], load_config(sys.argv[3]))
print("\n@@TYPES@@" + json.dumps(result))
"""


class PageTypeFixes:
    def __init__(self, paths, apps):
        self.paths, self.apps = paths, apps
        self.records = AppRecords(paths.data)        # the platform files them by project (SEC-50)
        self._lock = threading.Lock()
        self._done = threading.Condition(self._lock)
        self._running = {}           # kept file -> {"asked": corrections said, "ran": the last said a run read, "out",
        #                              "app": whose corrections a run reads, None: those kept (NEW-234)}
        self._reworked = {}          # kept file -> the crawl's stamp it was last worked out again for (NEW-234)

    # ---------------- reading ----------------

    def _pipeline(self):
        from qeip.commands import load_pipeline_module
        return load_pipeline_module(self.paths.src / "type_corrections.py")

    def file(self, folder):
        """Where the request's project keeps the corrected types of the crawl in `folder`."""
        folder = Path(folder)
        tag = hashlib.sha1(str(folder.resolve()).lower().encode("utf-8")).hexdigest()[:10]
        return self.records.folder("page_types") / f"{re.sub(r'[^\w.-]+', '_', folder.name)}.{tag}.json"

    def kept(self, folder, wait_s=REWORK_WAIT_S):
        """The corrected types of the crawl as it is now ({"types": {page folder: type id}, "names", ...}), None:
        none kept. When the crawl changed since they were worked out (a page crawled, its folders named again, a page
        crawled differently) they are worked out again from the corrections kept with them (NEW-234), once per
        change of the crawl, and kept in their place; None while that runs past wait_s (the crawl's own types)."""
        file = self.file(folder)
        if not file.is_file():
            return None
        pipeline = self._pipeline()
        data = pipeline.load(folder, file, again=False)        # the portal never loads the crawl pipeline itself
        if data is None and pipeline.reworkable(folder, file):
            stamp = pipeline.crawl_stamp(folder)
            with self._lock:
                tried = self._reworked.get(str(file)) == stamp
                self._reworked[str(file)] = stamp
            if not tried:
                self._work(None, folder, wait_s)
                data = pipeline.load(folder, file, again=False)
        return data

    def stamp(self, folder):
        """What a summary made with the corrected types is kept by (the kept file as it is now)."""
        try:
            stat = self.file(folder).stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def env(self, folder):
        """A build's environment for the crawl it builds from: the file of its corrected types, when there is one -
        also one the crawl changed since: the build works them out again itself (type_corrections.load, NEW-234)."""
        file, pipeline = self.file(folder), self._pipeline()
        held = file.is_file() and (self.kept(folder, wait_s=0) or pipeline.reworkable(folder, file))
        return {pipeline.ENV: str(file)} if held else {}

    # ---------------- a person's correction ----------------

    def say(self, app, src, entries, pages, say):
        """
        Saves what a person says of the screens they selected (pages: their page folders on the map; say: apart,
        together or own) as lines of the crawl settings, and works the crawl's types out again.
        -> (before, after, answer): the crawl settings' corrections before and after, the answer for the screen.
        ValueError({field: why}): a bad pair, refused before anything is saved.
        """
        if say not in SAYINGS:
            raise ValueError({"say": "apart, together or own"})
        key, count = SAYINGS[say]
        if not isinstance(pages, list) or len(pages) != count or len(set(map(str, pages))) != count:
            raise ValueError({"pages": "two different screens" if count == 2 else "one screen"})
        by_folder = {e.get("folder") or e.get("name"): e for e in entries}
        chosen = []
        for folder in pages:
            e = by_folder.get(folder)
            if e is None or e.get("status") != "crawled" or not e.get("url"):
                raise ValueError({"pages": f"{folder} is not a crawled page of this crawl"})
            if e.get("captured"):
                raise ValueError({"pages": f"{folder} is a test run's snapshot: it takes the type of the crawled page "
                                           "at its address - select that page"})
            chosen.append(e)
        if say == "own":
            pairs = self._own_pairs(chosen[0], entries)
        else:
            if chosen[0].get("template") and chosen[0].get("template") == chosen[1].get("template"):
                raise ValueError({"pages": f"both screens have one address pattern ({chosen[0]['template']}): "
                                           "page types are told apart by address pattern, so these two cannot be"})
            pairs = [(self._word(chosen[0]), self._word(chosen[1]))]
        raw = self.apps.raw_config(app)
        types = ((raw.get("site") or {}).get("page_types") or {}) if isinstance(raw.get("site"), dict) else {}
        lists = {name: [str(x) for x in (types.get(name) or [])] for name in KEYS}
        before = {name: list(lines) for name, lines in lists.items()}
        other = "one_type" if key == "not_one_type" else "not_one_type"
        added = []
        for a, b in pairs:
            same = lambda line: sorted(line.split()) == sorted((a, b))
            lists[other] = [line for line in lists[other] if not same(line)]     # what was said before is replaced
            if not any(same(line) for line in lists[key]):
                lists[key].append(f"{a} {b}")
                added.append(f"{a} {b}")
        changes = {KEYS[name]: lists[name] for name in KEYS if lists[name] != before[name]}
        if changes:
            self.apps.save_config(app, changes)          # the crawl settings' own checks and store
        answer = {"saved": added, "list": key, "retyped": self.retype(app, src["folder"])}
        return before, lists, answer

    def _word(self, page):
        """The word a correction names a page by: its URL, a journey's page its address pattern (NEW-232)."""
        return self._pipeline().correction_word(page)

    def _own_pairs(self, page, entries):
        """A screen that is a type of its own: not one type with its type's first page; the first page itself: with
        each other address pattern of its type."""
        kind = page.get("page_type")
        mates = [e for e in entries if kind and e.get("page_type") == kind and e is not page and e.get("url")
                 and e.get("status") == "crawled" and not e.get("captured")
                 and e.get("template") != page.get("template")]
        if not mates:
            raise ValueError({"pages": f"{page.get('folder')} shares its type with no page of another address "
                                       "pattern: it is a type of its own already, or its type's pages are told apart "
                                       "by nothing but their address"})
        first = next((e for e in entries if e.get("page_type") == kind and e.get("status") == "crawled"
                      and not e.get("captured")), None)
        if first is not page:
            return [(self._word(page), self._word(mates[0]))]
        seen, out = set(), []
        for e in mates:
            if e.get("template") not in seen:
                seen.add(e.get("template"))
                out.append((self._word(page), self._word(e)))
        return out

    # ---------------- the crawl's types worked out again ----------------

    def retype(self, app, folder, wait_s=WAIT_S):
        """Works the crawl's types out again with the application's corrections, in a process of its own, and keeps
        the result. A correction said while the types are being worked out has them worked out once more after, with
        it: the answer is always that of a run that read it. -> {"done": True, "types_before", "types_after",
        "moved"} | {"done": False} (still working) | {"done": True, "error"}."""
        return self._work(app, folder, wait_s)

    def _work(self, app, folder, wait_s):
        """One run at a time per kept file (retype). app None: the kept types worked out again from the corrections
        kept with them (kept, NEW-234) - a run already working, or asked, answers that; a correction said outranks it."""
        file = self.file(folder)
        key = str(file)
        with self._lock:
            job = self._running.get(key)
            start = job is None
            if start:
                job = self._running[key] = {"asked": 0, "ran": 0, "out": {}, "app": app}
            if start or app is not None:
                job["asked"] += 1
                job["app"] = app if app is not None else job["app"]
            mine = job["asked"]

        def work():
            while True:
                with self._lock:
                    target, whose = job["asked"], job["app"]
                try:
                    out = self._retype(whose, Path(folder), file)
                except Exception as exc:          # a crawl that cannot be read: said on the screen, nothing kept
                    out = {"error": str(exc)[:300]}
                with self._lock:
                    job.update(out=out, ran=target)
                    self._done.notify_all()
                    if job["asked"] == target:
                        self._running.pop(key, None)
                        return

        if start:
            threading.Thread(target=work, daemon=True, name=f"page-types-{Path(folder).name}").start()
        with self._lock:
            if not self._done.wait_for(lambda: job["ran"] >= mine, timeout=wait_s):
                return {"done": False}
            return {"done": True, **job["out"]}

    def _retype(self, app, folder, file):
        """app None: the kept types worked out again from the corrections kept with them (NEW-234)."""
        from qeip.jobs import python_exe
        source = ["--kept", str(file)] if app is None else [str(self.apps.config_path(app))]
        r = subprocess.run([python_exe(self.paths.repo), "-c", RETYPE, str(self.paths.src), str(folder), *source],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=RETYPE_TIMEOUT_S, cwd=str(self.paths.src))
        marker = (r.stdout or "").rfind("@@TYPES@@")
        if r.returncode or marker < 0:
            lines = [x for x in (r.stderr or r.stdout or "").strip().splitlines() if x.strip()]
            raise RuntimeError(lines[-1] if lines else f"exit code {r.returncode}")
        result = json.loads(r.stdout[marker + len("@@TYPES@@"):])
        if result is None:
            return {}                     # nothing kept for this crawl any more: nothing to work out again
        if result.get("types") or result.get("names") or app is None:
            write_json(file, result)      # worked out again: the corrections kept for the crawl's next change too
        elif file.exists():
            file.unlink()                 # no correction changes a page: nothing to keep
        return {"types_before": result.get("types_before"), "types_after": result.get("types_after"),
                "moved": len(result.get("moved") or [])}
