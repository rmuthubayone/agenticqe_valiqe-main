"""
Writes THIRD_PARTY_NOTICES.md: the packages BayOne VALIQE depends on, with version and licence type, read from the
metadata already installed (no network).

    python agent/src/third_party_notices.py [--node-dir DIR ...] [--out FILE]
    python agent/src/third_party_notices.py --lock FILE      the pins the hashed lock is made from (docs/DEPENDENCIES.md)

Python: the packages pyproject.toml names (its dependencies and the robot extra) and everything they require, from
the active environment's metadata. Node: each --node-dir is a folder holding node_modules (the root package.json's install, and the
runtime a generated Playwright project installs); the package.json of each package says its version and licence.
This lists licence types only; it does not choose or state VALIQE's own licence.
"""
import argparse
import json
import re
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _licence(md):
    expr = md.get("License-Expression")
    if expr:
        return expr
    text = (md.get("License") or "").strip()
    if text and len(text) < 60 and "\n" not in text:
        return text
    found = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or [] if c.startswith("License ::")]
    return "; ".join(found) or "not stated in the package metadata"


def direct_requirements(pyproject=ROOT / "pyproject.toml", extras=("robot",)):
    """The requirement strings a delivery installs: pyproject.toml's dependencies and the named extras (by default the
    robot one: the lock covers the core and Robot Framework; the other extras are optional needs, installed by choice)."""
    project = tomllib.loads(Path(pyproject).read_text(encoding="utf-8"))["project"]
    optional = project.get("optional-dependencies", {})
    return list(project.get("dependencies", [])) + [r for e in extras for r in optional.get(e, [])]


def python_packages(pyproject=ROOT / "pyproject.toml"):
    wanted, seen, rows = [], set(), {}
    for req in direct_requirements(pyproject):
        m = re.match(r"\s*([A-Za-z0-9_.-]+)", req)
        if m:
            wanted.append(_norm(m.group(1)))
    direct = set(wanted)
    while wanted:
        name = wanted.pop()
        if name in seen:
            continue
        seen.add(name)
        try:
            md = metadata.metadata(name)
        except metadata.PackageNotFoundError:
            rows[name] = ("not installed", "not installed", name in direct)
            continue
        rows[name] = (md["Version"], _licence(md), name in direct)
        for req in metadata.requires(name) or []:
            if "extra ==" in req:
                continue
            m = re.match(r"\s*([A-Za-z0-9_.-]+)", req)
            if m:
                wanted.append(_norm(m.group(1)))
    return rows


def node_packages(node_dir):
    rows = {}
    for pj in Path(node_dir, "node_modules").rglob("package.json"):
        if pj.parent.parent.name == "node_modules" or pj.parent.parent.parent.name == "node_modules":
            try:
                d = json.loads(pj.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not d.get("name") or not d.get("version"):
                continue
            lic = d.get("license") or d.get("licenses") or "not stated in the package metadata"
            if isinstance(lic, list):
                lic = " OR ".join(x.get("type", "") if isinstance(x, dict) else str(x) for x in lic)
            elif isinstance(lic, dict):
                lic = lic.get("type", "")
            rows[(d["name"], d["version"])] = str(lic)
    return rows


def lock_text(pyproject=ROOT / "pyproject.toml"):
    """The pins requirements-lock-hashes.txt is made from (GAP-86): every package the direct requirements resolve to in
    the current environment (the closure python_packages walks), one exact pin each, from the installed metadata - no
    network. pip-compile then adds the hashes (docs/DEPENDENCIES.md)."""
    rows = python_packages(pyproject)
    lines = ["# Pins of pyproject.toml's dependencies and robot extra and every package they pull in, as installed where",
             "# this list was made: the input of requirements-lock-hashes.txt (see docs/DEPENDENCIES.md).", ""]
    missing = []
    for name, (ver, _lic, _direct) in sorted(rows.items()):
        if ver == "not installed":
            missing.append(name)
        else:
            lines.append(f"{name}=={ver}")
    if missing:
        lines += ["", "# Required by a package but not installed here (a platform- or extra-only requirement): "
                  + ", ".join(missing)]
    return "\n".join(lines) + "\n"


def imported_names(code_dir):
    """Top-level module names VALIQE's own Python files import (agent/**/*.py, tests included)."""
    import ast
    names = set()
    for f in Path(code_dir).rglob("*.py"):
        if any(part in ("node_modules", ".venv", "__pycache__") for part in f.parts):
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except (SyntaxError, ValueError, OSError):
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names.update(a.name.split(".")[0] for a in n.names)
            elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                names.add(n.module.split(".")[0])
    return names


# Licences read at the package's source where its installed metadata states none (GAP-89): name -> (licence,
# source URL, date checked). A package moves off "no declared licence" only when its source states one.
# robotframework-robocop states Apache-2.0 in its PyPI classifiers (https://pypi.org/pypi/robotframework-robocop/json,
# 2026-11-27) and so was never on the list.
SOURCE_CHECKED = {
    "robotframework-sapguilibrary": ("Apache-2.0", "https://github.com/frankvanderkuur/robotframework-sapguilibrary/blob/master/LICENSE", "2026-11-27"),
    "clr-loader": ("MIT", "https://github.com/pythonnet/clr-loader/blob/master/LICENSE", "2026-11-27"),
}


def licence_findings(code_dir=None):
    """(copyleft, undeclared) from the installed packages' metadata. copyleft: (name, version, licence, imported by
    VALIQE) for each package whose licence names the GPL or LGPL (an alternative such as "MIT OR GPL" counts: it is
    listed so the choice is recorded); undeclared: (name, version) of each with no licence in its metadata (GAP-88, GAP-89)."""
    used = imported_names(code_dir or ROOT / "agent")
    owners = metadata.packages_distributions()
    imported = {_norm(d) for n in used for d in owners.get(n, [])}
    copyleft, undeclared = [], []
    for dist in metadata.distributions():
        md = dist.metadata
        name, lic = md["Name"], _licence(md)
        if re.search(r"GPL|General Public", lic):
            copyleft.append((name, md["Version"], lic[:80], _norm(name) in imported))
        elif lic.startswith("not stated") and _norm(name) not in SOURCE_CHECKED:
            undeclared.append((name, md["Version"]))
    return sorted(copyleft, key=lambda r: r[0].lower()), sorted(undeclared, key=lambda r: r[0].lower())


def delivery_names(root=ROOT):
    """Normalised package names a delivery installs: every pin in requirements*.txt (the hashed lock), and every
    dependency and extra in pyproject.toml."""
    names = set()
    for f in Path(root).glob("requirements*.txt"):
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*([A-Za-z0-9_.-]+)", line)
            if m and not line.lstrip().startswith(("#", "-")):
                names.add(_norm(m.group(1)))
    project = tomllib.loads((Path(root) / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    for reqs in [project.get("dependencies", [])] + list(project.get("optional-dependencies", {}).values()):
        names.update(_norm(re.match(r"\s*([A-Za-z0-9_.-]+)", r).group(1)) for r in reqs)
    return names


def recorded_licences(root=ROOT):
    """The recorded licence table (agent/src/package_licences.json): ({name: licence}, {name: reason accepted})."""
    d = json.loads((Path(root) / "agent" / "src" / "package_licences.json").read_text(encoding="utf-8"))
    return d["licences"], d.get("accepted_copyleft", {})


def delivery_licence_problems(root=ROOT, table=None):
    """GAP-88: (copyleft, unrecorded) for the names a delivery installs (lock, requirements files, extras). copyleft:
    names whose recorded licence is GPL / LGPL and that nobody accepted in the table; unrecorded: names with no row.
    The licence is read from the recorded table, not from the running environment, so a package that is added to the
    lock or an extra without being installed here is still judged. Deliveries are built from the lock (Docker image),
    never from a shared environment. Both lists must be empty."""
    licences, accepted = recorded_licences(root) if table is None else table
    names = delivery_names(root)
    copyleft = sorted(n for n in names if re.search(r"GPL|General Public", licences.get(n, "")) and n not in accepted)
    return copyleft, sorted(n for n in names if not licences.get(n))


def copyleft_in_delivery(root=ROOT, table=None):
    return delivery_licence_problems(root, table)[0]


SOURCE_CHECKED_NOTE ="from each project's LICENSE file on its default branch"


def findings_section(code_dir=None):
    copyleft, undeclared = licence_findings(code_dir)
    out = ["## Licence findings in the environment this file was made from", "",
           "### GPL / LGPL licences", "",
           "| Package | Version | Licence | Imported by VALIQE |", "|---|---|---|---|"]
    out += [f"| {n} | {v} | {l.replace('|', '/')} | {'yes' if used else 'no'} |" for n, v, l, used in copyleft]
    needed = [n for n, _v, _l, used in copyleft if used]
    out += ["",
            "A package marked no is not in `pyproject.toml` or `requirements-lock-hashes.txt`: "
            "a delivery built from those files does not contain it, and it is outside the delivery. It only sits in "
            "a shared development environment (for example through a desktop-automation package another project "
            "installed). Never ship a whole environment; ship the lock. The shared environment is left as it is "
            "(no uninstalling there).",
            ("VALIQE imports: " + ", ".join(needed) + ". Each needs a decision on its licence and an alternative "
             "before delivery.") if needed else "VALIQE imports none of them.", "",
            "### Packages with no licence declared in their metadata", "",
            "No licence means no permission to redistribute until it is checked at the source. VALIQE's own local "
            "packages (notify, selfheal) are BayOne's code kept outside this repository, and their own project "
            "files need a proprietary `license` field; the others are third party, to be checked at their source "
            "before a delivery that contains them.", "",
            "| Package | Version |", "|---|---|"]
    out += [f"| {n} | {v} |" for n, v in undeclared]
    out += ["", "### Licences checked at the package's source", "",
            "The installed metadata of these states no licence; the source does (read " + SOURCE_CHECKED_NOTE + ").", "",
            "| Package | Licence | Source | Checked |", "|---|---|---|---|"]
    out += [f"| {n} | {l} | {u} | {d} |" for n, (l, u, d) in sorted(SOURCE_CHECKED.items())]
    return nl_join(out)


def nl_join(lines):
    return "\n".join(lines)


def build(pyproject, node_dirs):
    out = ["# Third-party notices", "",
           "Generated by `agent/src/third_party_notices.py` from `pyproject.toml` and the installed package metadata "
           "(Python), and from the installed `node_modules` of the Node projects named below (no network). It lists "
           "each package, its version and its licence type as the package states it. The full licence texts travel "
           "with each package (its distribution folder); a redistribution of VALIQE with these packages has to keep "
           "them and any NOTICE files.", "",
           "**VALIQE's own licence is not stated here.** No product LICENSE file exists in this repository; choosing "
           "and adding one needs the owner. VALIQE's own code is declared proprietary (all rights reserved by BayOne, "
           "`LicenseRef-Proprietary`) in `pyproject.toml` until then.", "",
           "## Python packages (pyproject.toml: the dependencies, the robot extra and what they require)", "",
           "| Package | Version | Licence | |", "|---|---|---|---|"]
    for name, (ver, lic, direct) in sorted(python_packages(pyproject).items()):
        out.append(f"| {name} | {ver} | {lic} | {'direct' if direct else 'required by another'} |")
    for label, d in node_dirs:
        rows = node_packages(d)
        out += ["", f"## Node packages: {label}", "", f"{len(rows)} packages.", "",
                "| Package | Version | Licence |", "|---|---|---|"]
        for (name, ver), lic in sorted(rows.items()):
            out.append(f"| {name} | {ver} | {lic.replace('|', '/')} |")
    out += ["", findings_section(), ""]
    out += ["", "Packages whose licence is an alternative (for example `MIT OR GPL-3.0-or-later`) are used under the "
            "permissive choice. A package that states no licence should be checked by hand before delivery.", ""]
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--node-dir", action="append", default=[], help="LABEL=DIR holding node_modules")
    ap.add_argument("--lock", metavar="FILE", help="write the pins the hashed lock is made from to FILE instead")
    ap.add_argument("--out", default=str(ROOT / "THIRD_PARTY_NOTICES.md"))
    a = ap.parse_args()
    if a.lock:
        Path(a.lock).write_text(lock_text(), encoding="utf-8", newline="\n")
        print("written", a.lock)
        raise SystemExit(0)
    dirs = [tuple(x.split("=", 1)) for x in a.node_dir]
    Path(a.out).write_text(build(ROOT / "pyproject.toml", dirs), encoding="utf-8", newline="\n")
    print("written", a.out)
