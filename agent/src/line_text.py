"""
The one answer to "is this line the same text" for comparing a person's file with a generated one (DEC-25): the
indentation and trailing spaces do not count, nothing inside the line does - a spacing change inside a string or a
selector is an edit. Used by learning_store (what a person changed, per place) and method_merge (which methods).
"""


def norm_line(line):
    return str(line).strip()


def norm_lines(lines):
    """The non-blank lines, each normalised."""

    return [norm_line(line) for line in lines if str(line).strip()]
