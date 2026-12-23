"""A name that clashes is resolved with a word, never a counter (owner rule): "Orders", "Orders copy",
"Orders copy another" ... The words are data (name_words.json). Once they are used up the time makes the name
distinct (a time, not a counter). One piece for every place that names something new: projects, groups, roles,
frameworks, test names, case files, removed folders."""

import json
import time
from pathlib import Path

_DATA = json.loads((Path(__file__).with_name("name_words.json")).read_text(encoding="utf-8"))
WORDS = tuple(_DATA["words"])
IMPORTED = _DATA["imported"]


def with_word(base, is_taken, sep=" ", lead=(), limit=None):
    """base when free, else base + lead words + one more word each time (is_taken(name) -> bool).
    limit: the longest name allowed; base is cut so the added words fit."""
    def fit(words):
        words = list(words)
        while limit is not None and len(words) > 1 and 1 + sum(len(sep) + len(w) for w in words) > limit:
            del words[0]                     # the chain is too long for the limit: the oldest words go, the newest stay
        tail = "".join(sep + w for w in words)
        if limit is None:
            return base + tail
        head = base[:max(1, limit - len(tail))].rstrip(sep + "-_ ") or base[:1]
        return (head + tail)[:limit]
    if not is_taken(base):
        return base
    chain = list(lead)
    for word in (None,) + WORDS:
        if word:
            chain.append(word)
        if chain and not is_taken(fit(chain)):
            return fit(chain)
    for _ in range(1000):                    # words used up: the time (finer each round) tells them apart
        name = fit([*chain, time.strftime("%Y%m%d%H%M%S") + f"{int(time.time() * 1000) % 1000:03d}"])
        if not is_taken(name):
            return name
        time.sleep(0.001)
    raise ValueError("no free name")


def finer_time(now=None):
    """The time to the millisecond: tells two things made in one second apart (a time, never a counter)."""
    now = now or time.time()
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}"
