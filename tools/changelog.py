"""Builds CHANGELOG.md from commit subjects (GAP-73, DEC-19).

VERSION (repository root) stays the source of the number. Releases are git tags named v<number>. Between two
versions the commit subjects are grouped by their item prefix (BUG, GAP, ARC ...); a subject without one goes under
"Other". The commits after the newest tag are listed under the number in VERSION; when that number has no tag yet,
the script prints the `git tag` command for the owner to run. It never runs a git write itself.

    python tools/changelog.py                 print the changelog
    python tools/changelog.py --write         write CHANGELOG.md (not tracked: made at release)
    python tools/changelog.py --repo <folder> another repository (tests use a temp one)
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ITEM = re.compile(r"^([A-Za-z]{2,6})-(\d+)\b")
INTEGRATION = re.compile(r"^r\d+[\w-]*:", re.I)
SKIP = re.compile(r"^(merge\b|fixup!|squash!)", re.I)
ORDER_LAST = ("Integration", "Other")
FORBIDDEN_FILE = Path("agent") / "tests" / "data" / "doc_forbidden_words.json"   # the words no document may contain


def forbidden_words(repo):
    """The regular expressions of the document test's forbidden-words data file (the repository's own, else this
    checkout's): client, application and test names. A generated changelog leaves them out too."""
    for base in (Path(repo), Path(__file__).resolve().parents[1]):
        try:
            words = json.loads((base / FORBIDDEN_FILE).read_text(encoding="utf-8")).get("words") or []
            return re.compile("|".join(words), re.I) if words else None
        except (OSError, ValueError):
            continue
    return None


def neutral(subject, words):
    """The subject without any word the list forbids (the whole word the match sits in), spaces closed up."""
    if words is None:
        return subject
    cleaned = re.sub(r"\S*(?:" + words.pattern + r")\S*", "", subject, flags=re.I)
    return re.sub(r"\s{2,}", " ", cleaned).strip(" -:,;")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
                          encoding="utf-8").stdout


def version_of(repo):
    try:
        return (Path(repo) / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def tags(repo):
    """[(tag, commit)] of the version tags (v<number>), oldest first by their commit's position."""
    found = []
    for name in git(repo, "tag", "--list", "v[0-9]*").split():
        found.append((name, git(repo, "rev-list", "-n", "1", name).strip()))
    order = {c: i for i, c in enumerate(reversed(git(repo, "rev-list", "HEAD").split()))}
    return sorted((t for t in found if t[1] in order), key=lambda t: order[t[1]])


def subjects(repo, since=None, until="HEAD"):
    rng = f"{since}..{until}" if since else until
    words = forbidden_words(repo)
    return [n for n in (neutral(s, words) for s in git(repo, "log", "--format=%s", rng).splitlines()) if n.strip()]


def group_of(subject):
    match = ITEM.match(subject)
    if match:
        return match.group(1).upper()
    return "Integration" if INTEGRATION.match(subject) else "Other"


def grouped(lines):
    groups = {}
    for line in lines:
        if SKIP.match(line):
            continue
        groups.setdefault(group_of(line), []).append(line)
    keys = sorted((k for k in groups if k not in ORDER_LAST)) + [k for k in ORDER_LAST if k in groups]
    return [(k, groups[k]) for k in keys]


def section(title, lines):
    out = [f"## {title}", ""]
    groups = grouped(lines)
    if not groups:
        out += ["No changes recorded.", ""]
    for key, items in groups:
        out += [f"### {key}", ""] + [f"- {s}" for s in items] + [""]
    return "\n".join(out)


def build(repo):
    """(the changelog text, the git tag command to make the current version's release or None)."""
    repo = Path(repo)
    version = version_of(repo)
    marks = tags(repo)
    parts = ["# Changelog", "",
             "Built by tools/changelog.py from commit subjects, grouped by item prefix. The number in VERSION is the "
             "current release; releases are git tags named v<number>.", ""]
    tagged = {t for t, _ in marks}
    newest = marks[-1] if marks else None
    pending = subjects(repo, newest[0] if newest else None)
    command = None
    if version and f"v{version}" not in tagged:
        parts.append(section(f"{version} (not tagged yet)", pending))
        command = f'git tag -a v{version} -m "VALIQE {version}" {git(repo, "rev-parse", "HEAD").strip()}'
    elif pending:
        parts.append(section("Unreleased", pending))
    for i in range(len(marks) - 1, -1, -1):
        tag = marks[i][0]
        previous = marks[i - 1][0] if i else None
        parts.append(section(tag[1:], subjects(repo, previous, tag)))
    return "\n".join(parts).rstrip() + "\n", command


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--write", action="store_true", help="write CHANGELOG.md in the repository")
    args = ap.parse_args(argv)
    text, command = build(args.repo)
    if args.write:
        (Path(args.repo) / "CHANGELOG.md").write_text(text, encoding="utf-8")
        print(f"wrote {Path(args.repo) / 'CHANGELOG.md'}")
    else:
        sys.stdout.write(text)
    if command:
        print("\nTo release this version, run (this script never does):\n  " + command)
    return 0


if __name__ == "__main__":
    sys.exit(main())
