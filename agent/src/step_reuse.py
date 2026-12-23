"""
Per-step reuse in element finding (GAP-08): when a test is built again, a step whose text, page scans and finding
settings are unchanged takes the element found for it last time; only a changed step, or one whose page scans
changed, is found again - one edited step no longer re-finds every element of the test.

What each found step depended on is recorded beside the step plan (REUSE_FILE, written by locator_agent):

    {"context": <the build's finding settings: code, settings, learned examples - the caller's key>,
     "steps": {"<step>": {"step": <the step as read: its text, action, data, plan arguments - a hash>,
                          "scans": {"<scan source>": <that scan's elements - a hash>, ...},
                          "numbers": {"<scan source>": <its scan number>, ...},
                          "before": <the scan source the step went on from, or null>,
                          "result": <the step's result as the locator gave it>}}}

A step is reused when the record holds for it now: the same context, the same step hash, every scan its element is
in (and the scan it went on from) with the same elements under the same number, and the element still in the pool.
Only a found element (MATCH) is reused; any other outcome is found again. Nothing here depends on a framework.

A step a live run proved (run_repair's section "Proof", NEW-133) whose text is the same takes its proven element
back before any search when the element is still in the pool, also when its page scans changed: the earlier record
of the step (whatever the finding settings) with its scans renumbered by their sources. A proven element no longer
in the pool, or a record whose scans or reveal actions are gone, is found again.
"""

import hashlib
import json
from pathlib import Path

import scan_merger
from build_common import file_hash

REUSE_FILE = "step_reuse.json"
REUSED = "MATCH"
# Fields of a pool element that are no part of what a scan shows (where the merge put it, why it was kept).
UNSHOWN_FIELDS = {"key", "scans", "occurrences", "retention_reason"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


# The modules finding an element besides those the build keys the stage on (stage_reuse MODEL_STAGE_CODE): a change
# in one finds every step again.
FINDING_CODE = ("locator_agent.py", "qe_common.py", "action_catalog.json", "verify_checks.py", "table_rows.py",
                "paging_steps.py", "step_reuse.py")


def finding_key(key):
    """The caller's key of the build's finding settings, with this code's own files."""

    here = Path(__file__).parent
    files = {name: file_hash(here / name) if (here / name).exists() else None for name in FINDING_CODE}
    return digest({"settings": key, "code": files})


def identity_of(element):
    """The merger's identity of an element as text (it survives a JSON file): what a run's proof keeps."""

    return json.dumps(scan_merger.element_identity(element), sort_keys=True, default=str)


def step_hash(step):
    """The step as the locator read it (build_step_contexts: text, action, data, the plan's arguments), hashed."""

    return digest(step)


def scan_names(sources):
    """{scan number: its source's name} of the merged pool's scans (metadata sources); the number when none."""

    names = {}
    for entry in sources or ():
        if isinstance(entry, dict) and entry.get("scan") is not None:
            names[int(entry["scan"])] = str(entry.get("source") or entry["scan"]).replace("\\", "/")
    return names


def scan_prints(elements, sources):
    """{scan source: (scan number, hash of the elements that scan holds)} of the pool."""

    names = scan_names(sources)
    shown = {}
    for element in elements:
        seen = {key: value for key, value in element.items() if key not in UNSHOWN_FIELDS}
        for scan in element.get("scans") or ():
            shown.setdefault(int(scan), []).append(digest(seen))
    return {names.get(scan, str(scan)): (scan, digest(sorted(prints))) for scan, prints in shown.items()}


def result_scans(result):
    """The scan numbers a found step's result depends on: its element's, the one it uses, where it lands, its
    pre-actions'."""

    scans = set((result.get("element") or {}).get("scans") or ())
    for value in (result.get("scan"), result.get("lands_in")):
        if value is not None:
            scans.add(value)
    for pre in result.get("pre_actions") or ():
        if pre.get("scan") is not None:
            scans.add(pre["scan"])
    return {int(scan) for scan in scans}


def record(step, result, before, prints):
    """What a found step depended on, with its result; None for any other outcome (it is found again)."""

    if result.get("status") != REUSED or not result.get("element"):
        return None
    by_number = {number: (name, print_) for name, (number, print_) in prints.items()}
    scans = {by_number[scan][0]: by_number[scan][1] for scan in result_scans(result) if scan in by_number}
    if len(scans) != len(result_scans(result)):
        return None
    return {
        "step": step_hash(step),
        "scans": scans,
        "numbers": {name: number for name, (number, _) in prints.items() if name in scans},
        "before": by_number[before][0] if before in by_number else None,
        "result": result,
    }


class Reuse:
    """The earlier record of a build's found steps, and what this build reuses of it."""

    def __init__(self, path=None, context=None, proven=None):
        self.context = context
        self.earlier = {}
        self.recorded = {}          # the earlier record whatever its settings: a proven step's (take_proven)
        # {label: {"identity", "text"}} of the steps a live run proved (run_repair.proven_for_search)
        self.proven = {str(label): known for label, known in (proven or {}).items()
                       if isinstance(known, dict) and known.get("identity")}
        self.reused = []
        self.restored = []          # the proven steps take_proven gave back
        self.records = {}
        if path is None or context is None:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and isinstance(data.get("steps"), dict):
            self.recorded = data["steps"]
            if data.get("context") == context:
                self.earlier = data["steps"]

    def take(self, step, before, prints, by_key):
        """The earlier result of the step when the record holds now (see the module's note), else None."""

        entry = self.earlier.get(str(step["step"]))
        if not isinstance(entry, dict) or entry.get("step") != step_hash(step):
            return None
        result = entry.get("result") or {}
        for name, print_ in (entry.get("scans") or {}).items():
            number, now = prints.get(name, (None, None))
            if now != print_ or number != (entry.get("numbers") or {}).get(name):
                return None
        names = {number: name for name, (number, _) in prints.items()}
        if entry.get("before") != names.get(before):
            return None
        element = by_key.get((result.get("element") or {}).get("key"))
        keys = [pre.get("key") for pre in result.get("pre_actions") or ()]
        if element is None or any(key not in by_key for key in keys):
            return None
        shown = {key: value for key, value in element.items() if key not in UNSHOWN_FIELDS}
        if shown != {key: value for key, value in result["element"].items() if key not in UNSHOWN_FIELDS}:
            return None
        self.reused.append(step["step"])
        return {**result, "element": element, "reused": True}

    def take_proven(self, step, prints, by_key, by_identity):
        """A proven step's earlier result with its proven element as the pool has it now (see the module's note),
        its scans renumbered by their sources; None when the element, a scan or a reveal action is gone."""

        known = self.proven.get(str(step.get("label") or step["step"])) or {}
        entry = self.recorded.get(str(step["step"]))
        if (not known or known.get("text") != step.get("description") or not isinstance(entry, dict)
                or entry.get("step") != step_hash(step)):
            return None
        element = by_identity.get(known["identity"])
        result = entry.get("result") or {}
        now = {name: number for name, (number, _) in prints.items()}
        renumber = {number: now.get(name) for name, number in (entry.get("numbers") or {}).items()}

        def scan_now(scan):
            return None if scan is None else renumber.get(scan)

        pre_actions = [{**pre, **({"scan": scan_now(pre["scan"])} if pre.get("scan") is not None else {})}
                       for pre in result.get("pre_actions") or ()]
        wanted = [result.get("scan"), result.get("lands_in")] + [pre.get("scan")
                                                                for pre in result.get("pre_actions") or ()]
        if (element is None or any(scan is not None and scan_now(scan) is None for scan in wanted)
                or any(pre.get("key") not in by_key for pre in pre_actions)):
            return None
        scans = element.get("scans") or []
        scan = scan_now(result.get("scan"))
        restored = {**result, "status": REUSED, "element": element, "selected_key": element["key"],
                    "scan": scan if scan in scans or not scans else min(scans), "reused": True}
        if result.get("lands_in") is not None:
            restored["lands_in"] = scan_now(result["lands_in"])
        if pre_actions:
            restored["pre_actions"] = pre_actions
        self.restored.append(step["step"])
        return restored

    def keep(self, step, result, before, prints):
        """Records what the step's result depended on (record), for the next build."""

        # A copy: the build adds to its results afterwards (the pages they are on, diagnoses), found again each time.
        copied = json.loads(json.dumps({key: value for key, value in result.items() if key != "reused"},
                                       default=str, ensure_ascii=False))
        entry = record(step, copied, before, prints)
        if entry is not None:
            self.records[str(step["step"])] = entry

    def save(self, path):
        """Writes the record for the next build (nothing without a context: reuse is off)."""

        if self.context is None:
            return
        Path(path).write_text(json.dumps({"context": self.context, "steps": self.records}, indent=1,
                                         ensure_ascii=False, default=str), encoding="utf-8")
