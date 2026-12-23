"""
Record ids: a record's ID, a number and a letter standing as a number are no word of a name - the one rule page
names (page_names), captured pages (crawl_scans) and clash words (clash_words.readable) use.

Kept apart from page_names so a module that needs only this rule (a model stage's, clash_words) does not import
the page namer and, through it, the crawler (stage_reuse.import_closure keys a stage on what it imports).

Usage:
    from record_ids import is_record_id, without_numbers, without_uuids
    is_record_id("9500123")                 -> True
    without_numbers("Invoices 2024")      -> "Invoices"
    without_uuids("accounts_<uuid>")        -> "accounts_ "
    without_record_ids("/accounts/<uuid>")  -> "/accounts/ "   (and a hash: no letter of an ID is a word, NEW-244)
    is_id_letters("ede-f-c-d-ae-a-a-e-aa")  -> True       (a UUID with its digits taken out: still an id)
"""

import re


UUID_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)
HEX_ID_RE = re.compile(r"^(?=.*\d)[0-9a-f]{8,}$", re.I)        # an object id, a hash: hex letters with a digit
DIGITS_ID_RE = re.compile(r"\d{5,}")                             # a long number, with or without letters: a record's number
HEX_LETTERS_RE = re.compile(r"^[a-f]+$", re.I)
ID_PIECES = 3                       # pieces of hex letters an id's leftover has at least, when the crawl shows the shape
ID_PIECES_ALONE = 5                 # ... and when nothing shows it: that many, at least half of them one letter ('a-aa-bde-e-bd-f':
                                    # 6 pieces, 3 one-letter; 'ede-f-c-d-ae-a-a-e-aa': 9, 6) - 'ab cd ef', 'a be cd ef ab' are words


def _letter_pieces(text):
    return [piece.lower() for piece in re.split(r"[^A-Za-z]+", str(text)) if piece]


def shows_id_shape(pieces, evidence):
    """
    True when the same crawl shows these letters as an ID's: a URL segment (evidence: the segments the crawl saw) that
    holds digits and leaves exactly these pieces once its digits are taken out, or is a UUID or a long hex id itself.
    """

    pieces = [piece.lower() for piece in pieces]
    for seen in evidence or ():
        seen = str(seen or "")
        if (re.search(r"\d", seen) or UUID_RE.match(seen)) and _letter_pieces(re.sub(r"\d+", "-", seen)) == pieces:
            return True
    return False


def is_id_letters(pieces, evidence=None):
    """
    The letters a record's ID leaves when its digits are taken out ('ede95f55-c0d8-5171-...' -> 'ede-f-c-d-ae-a-a-e-aa',
    a name made from it before: 'Ede f C d Ae a A e aa'): pieces of hex letters only (a-f), most of them one or two
    letters long. ID_PIECES_ALONE or more of them, half one letter, are an ID's on their own shape; fewer (ID_PIECES or more) only when
    the same crawl shows that shape with digits (evidence: the URL segments the crawl saw; shows_id_shape) - ordinary
    short words ('ab cd ef', 'be a bad') are never an ID. pieces: a text (split at anything not a letter) or its pieces.
    No word of a name, and no page or page type is named from it (NEW-201).
    """

    if isinstance(pieces, str):
        pieces = re.split(r"[^A-Za-z]+", pieces)
    pieces = [piece for piece in pieces if piece]
    if (len(pieces) < ID_PIECES or not all(HEX_LETTERS_RE.match(piece) for piece in pieces)
            or 2 * sum(len(piece) <= 2 for piece in pieces) <= len(pieces)):
        return False
    alone = len(pieces) >= ID_PIECES_ALONE and 2 * sum(len(piece) == 1 for piece in pieces) >= len(pieces)
    return alone or shows_id_shape(pieces, evidence)


def segments_seen(urls):
    """The URL segments (path and '#/' route) of the URLs a crawl or a recording saw: the evidence is_record_id takes."""

    seen = set()
    for url in urls or ():
        text = str(url or "").split("?")[0]
        seen.update(segment for segment in re.split(r"[/#]+", text.split("://")[-1]) if segment)
    return seen


def without_id_letters(words, evidence=None):
    """words without each run of neighbours that is an ID's letters (is_id_letters):
    ['Accounts', 'C', 'd', 'Ae', 'a', 'b'] -> ['Accounts']."""

    words, kept, run = list(words), [], []
    for word in words + [None]:
        if word is not None and HEX_LETTERS_RE.match(word):
            run.append(word)
            continue
        kept += [] if is_id_letters(run, evidence) else run
        run = []
        if word is not None:
            kept.append(word)
    return kept


def without_uuids(text):
    """A UUID inside a folder name or label ('shop_accounts_ede95f55-c0d8-...') left out."""

    return re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", " ", str(text or ""), flags=re.I)


def without_record_ids(text):
    """
    A text with each record ID in it blanked - a UUID, a hash or object id (hex letters and digits, 8 or more) - so no
    letter of one becomes a word of a name: '/accounts/e8d0d9b0-14cf-51b4-8a6d-3a72fb586fea' -> '/accounts/ ' (its
    letters would be 'Cf Fb Fea', NEW-244). The rest of the text, its separators too, stays as it was.
    """

    text = without_uuids(text)
    return re.sub(r"[A-Za-z0-9]+", lambda m: " " if UUID_RE.match(m.group(0)) or HEX_ID_RE.match(m.group(0))
                  else m.group(0), text)


def id_letter_words(words, texts):
    """
    The words that are only letters cut out of a record ID one of the texts holds - a UUID or a hash, its letter
    runs ('e8d0d9b0-14cf-51b4-8a6d-3a72fb586fea': 'e', 'd', 'b', 'cf', 'a', 'fb', 'fea') - compared without case:
    a name made from them before ('Account Cf Fb Fea', NEW-244) is told by the element's own link or id.
    """

    pieces = set()
    for text in texts or ():
        text = str(text or "")
        found = re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text, re.I)
        found += [t for t in re.findall(r"[A-Za-z0-9]+", text) if HEX_ID_RE.match(t) or UUID_RE.match(t)]
        pieces |= {piece.lower() for token in found for piece in re.findall(r"[a-f]+", token, re.I)}
    return [w for w in words if str(w).lower() in pieces]


def is_record_id(part, evidence=None):
    """
    A record's ID, not a word: a UUID, hex letters and digits of 8 or more (an object id, a hash) or a run of 5 or more
    digits ('9500123', 'REF0000000011'). A page name never comes from one - not from its letters either ('ede-f-c-d-ae-a-a-e-aa').
    """

    part = re.sub(r"\.\w{2,5}$", "", str(part or "").strip())
    return bool(UUID_RE.match(part) or HEX_ID_RE.match(part) or DIGITS_ID_RE.search(part)
                or " " not in part and is_id_letters(part, evidence))      # a segment or folder of an ID's letters


def without_numbers(text, evidence=None):
    """
    'Invoices 2024' -> 'Invoices': the numbers of a name left out. Also the rest of a record's ID ('Ede95f55' ->
    nothing; its letters are no word) and a letter standing at the end as a number would ('Details A' -> 'Details':
    a name with a letter for a suffix is told apart by a word instead).
    """

    words = [word for word in str(text or "").split() if not is_record_id(word, evidence)]
    words = without_id_letters(re.sub(r"\d+", " ", " ".join(words)).split(), evidence)    # and the letters an ID leaves
    words = [word for word in words if re.search(r"[^\W_]", word) or word in "-–—&"]   # marks alone ('( )', '••') are no word
    if len(words) > 1 and len(words[-1]) == 1 and words[-1].isalpha():
        words = words[:-1]
    return " ".join(words)
