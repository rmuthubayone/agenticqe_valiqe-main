"""
The one CSV writer of the platform's downloads (audit export, keyword usage, test cases): a cell that starts like a
spreadsheet formula (= + - @, tab, return) is kept as text, so opening a download never runs a formula someone typed
into a name or a message. Owner rule (27 Nov): one shared piece, never a second copy - every CSV download goes
through csv_bytes.
"""

import csv
import io
import json

FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    """A CSV cell as text: None is empty, a number stays a number, a list or object is JSON, and text that starts
    like a formula gets a leading quote."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return "'" + text if text[:1] in FORMULA_START else text


def csv_bytes(rows, header=None):
    """The rows (and a header row) as a CSV download: UTF-8 with the mark spreadsheets need, CRLF lines, every
    cell through safe_cell."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    if header:
        writer.writerow([safe_cell(h) for h in header])
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    return ("﻿" + buffer.getvalue()).encode("utf-8")
