"""The one check for a control character in a source file (a backslash escape that lost its backslash), shared by the
portal's page check and the source check."""

import re

# tab, line feed and carriage return are text; every other control character is a lost escape
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def find(files):
    """'name line N: the characters round it' for each control character in the files."""
    found = []
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        for m in CONTROL.finditer(text):
            found.append(f"{f.name} line {text.count(chr(10), 0, m.start()) + 1}: {ascii(text[max(m.start() - 6, 0):m.start() + 6])}")
    return found
