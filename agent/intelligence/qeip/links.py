"""Portal links the server builds (search results, feeds, notices): one place that encodes an id for the address.

The portal's router splits the address on "/" and decodes each part once (ui/js/app.js parseHash), so a name
holding "/", "?", "#", "%" or a space must be percent-encoded here, part by part.
"""

from urllib.parse import quote


def part(value):
    """One address part: every character that is not unreserved is percent-encoded (JavaScript's decodeURIComponent reads it back)."""
    return quote(str(value), safe="")


def hash_link(*parts):
    """'#/a/b/c' from its parts, each encoded: hash_link("asb", "scenario", "Pay/Refund") == '#/asb/scenario/Pay%2FRefund'."""
    return "#/" + "/".join(part(p) for p in parts)
