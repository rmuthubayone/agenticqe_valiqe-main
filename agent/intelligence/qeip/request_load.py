"""
Request load: how many requests the portal gets per person per minute, so the request limit (DEC-03,
server.requests_per_minute) can be set from real use.

Counting is the limiter's own (web.RateLimiter.hit): the same key, the same classification (a person's own request, or a
screen's background refresh) and the same requests (pages and the live stream are not counted by the limiter, so not
here). Nothing is classified twice; the limiter only hands each request to RequestCounter.note().

    RequestCounter   keeps the counts of the minute in memory (a few integers per person). The request path only adds
                     to memory. One background flusher (started and stopped with the portal) writes the minutes that
                     have ended to the database, one row per person per minute, in small batches so the database's
                     lock is held only briefly. When writes fail it waits longer between tries, and memory is capped:
                     beyond the cap the oldest person-minutes are dropped and counted (`dropped`). What is in memory is
                     written at shutdown. Only counts are kept: no path, query string, body or address.
    RequestLoad      the admin figures over a period, worked out by the database (named statements), with the
                     rows behind each figure fetched limited.

Who is counted: a signed-in person under their user key; everybody not signed in together under one neutral
"not signed in" (their address is neither kept nor hashed). The limit and the counts are per portal process.

What a count means: "own" and "background" are every request that arrived (accepted or refused); "refused_own" and
"refused_background" are the part of them the limiter answered 'Too many requests'. A minute in which a person made no
request has no row, so percentiles are over the minutes in which the person (or the background refresh) asked at all.
"""

import threading
import time

MINUTE = 60
MAX_HELD = 20000                     # person-minutes held in memory; beyond it the oldest are dropped and counted
BATCH = 200                          # rows per write: the database's lock is held only briefly
FLUSH_S = 10                         # seconds between the flusher's writes
MAX_BACKOFF_S = 300                  # the longest wait between tries while writes fail
EVIDENCE_ROWS = 25                   # the rows behind a figure: the highest ones
TOP_PEOPLE = 10
MIN_SPAN_S = 86400                   # under a day of data the view says "too little data yet"
NOT_SIGNED_IN = "not signed in"


def person_of(caller):
    """Who a limiter key is in the counts: the signed-in person (user:<name>), else everybody not signed in together."""
    return caller if caller.startswith("user:") else NOT_SIGNED_IN


class RequestCounter:
    """The counts of requests per person per minute, in memory until their minute has ended."""

    def __init__(self, write, clock=time.time, cap=MAX_HELD, batch=BATCH, interval=FLUSH_S):
        self.write = write                  # (rows) -> None: rows are (person, minute, own, background, refused_own, refused_background)
        self.clock, self.cap, self.batch, self.interval = clock, cap, batch, interval
        self.dropped = 0                    # person-minutes lost because writes kept failing and memory was full
        self._counts = {}                   # (person, minute start) -> [own, background, refused_own, refused_background]
        self._lock = threading.Lock()
        self._flusher = None
        self._stop = threading.Event()

    def note(self, person, background, refused):
        """One request the limiter saw: whose, of which kind, and whether it was refused. Memory only."""
        minute = int(self.clock() // MINUTE) * MINUTE
        with self._lock:
            row = self._counts.setdefault((person, minute), [0, 0, 0, 0])
            row[1 if background else 0] += 1
            if refused:
                row[3 if background else 2] += 1
            if len(self._counts) > self.cap:
                self._shed()

    def _shed(self):
        """Over the cap (the caller holds the lock): drop the oldest person-minutes, down to 90 % of the cap."""
        keep = int(self.cap * 0.9)
        for key in sorted(self._counts, key=lambda k: k[1])[:len(self._counts) - keep]:
            del self._counts[key]
            self.dropped += 1

    def _take(self, everything):
        minute = int(self.clock() // MINUTE) * MINUTE
        with self._lock:
            ended = sorted((k for k in self._counts if everything or k[1] < minute), key=lambda k: k[1])[:self.batch]
            rows = [(k[0], k[1], *self._counts.pop(k)) for k in ended]
        return rows

    def _put_back(self, rows):
        with self._lock:
            for person, at, *counts in rows:
                mine = self._counts.setdefault((person, at), [0, 0, 0, 0])
                for i, n in enumerate(counts):
                    mine[i] += n
            if len(self._counts) > self.cap:
                self._shed()

    def flush(self, everything=False):
        """Write the minutes that have ended (everything: the open one too, which a later request adds to) in batches
        of at most `batch` rows. False when a write failed: the batch is put back whole, to be tried again."""
        while True:
            rows = self._take(everything)
            if not rows:
                return True
            try:
                self.write(rows)
            except Exception:
                self._put_back(rows)
                return False

    # ---------------- the one flusher ----------------

    def start(self):
        """Start the flusher; a second call while it runs does nothing (there is only ever one)."""
        with self._lock:
            if self._flusher is not None and self._flusher.is_alive():
                return self._flusher
            self._stop.clear()
            self._flusher = threading.Thread(target=self._loop, name="request-count-flusher", daemon=True)
            self._flusher.start()
            return self._flusher

    def next_delay(self, delay, ok):
        """The wait before the next try: the interval after a write that worked, twice as long after each failure."""
        return self.interval if ok else min(max(delay, self.interval) * 2, MAX_BACKOFF_S)

    def _loop(self):
        delay = self.interval
        while not self._stop.wait(delay):
            delay = self.next_delay(delay, self.flush())

    def stop(self):
        """Stop the flusher and write what is in memory, the open minute too (one last try)."""
        self._stop.set()
        flusher = self._flusher
        if flusher is not None and flusher is not threading.current_thread():
            flusher.join(timeout=10)
        self._flusher = None
        return self.flush(everything=True)


class RequestLoad:
    """The admin view of the stored counts."""

    def __init__(self, store, settings, counter=None, clock=time.time):
        self.store, self.settings, self.counter, self.clock = store, settings, counter, clock

    def limit(self):
        try:
            return int(self.settings.get("server.requests_per_minute") or 0)
        except (TypeError, ValueError):
            return 0

    def report(self, days=7):
        """The figures for the last `days` days, each with the rows behind it (the highest few, said when limited)."""
        now = self.clock()
        days = max(1, int(days))
        limit = self.limit()
        since, until = now - days * 86400, now + MINUTE
        span = self.store.request_minutes_span()
        first = span["first"]
        out = {"days": days, "limit": limit, "background_limit": limit * 4, "minutes_kept_from": first,
               "too_little": first is None or (now - first) < MIN_SPAN_S, "now": int(now),
               "not_recorded": self.counter.dropped if self.counter else 0}
        stats = self.store.request_stats(since, until, limit, TOP_PEOPLE)
        out["person_minutes"] = stats["n"]
        if not stats["n"]:
            return {**out, "figures": None, "evidence": {}, "limited": [], "top_people": [],
                    "reading": "too little data yet" if out["too_little"] else "No requests were counted in this period."}
        figures = {k: stats[k] for k in ("busiest_own", "busiest_background", "p95_own", "p95_background",
                                         "refused_own", "refused_background")}
        figures["minutes_over_limit"] = stats["over_limit"]            # None: no limit is set
        figures["refused"] = figures["refused_own"] + figures["refused_background"]
        want = EVIDENCE_ROWS + 1                                          # one more than shown tells whether it was limited
        asks = {"busiest_own": ("own", 1), "busiest_background": ("background", 1),
                "p95_own": ("own", figures["p95_own"] or 1), "p95_background": ("background", figures["p95_background"] or 1),
                "minutes_over_limit": ("over", 1), "refused": ("refused", 1)}
        evidence, limited = {}, []
        for key, (which, least) in asks.items():
            rows = self.store.request_rows(which, since, until, limit, least, want)
            if len(rows) > EVIDENCE_ROWS:
                limited.append(key)
            evidence[key] = rows[:EVIDENCE_ROWS]
        if out["too_little"]:
            reading = "too little data yet"
        elif limit > 0:
            reading = f"Busiest minute so far: {figures['busiest_own']} own requests, limit {limit}"
        else:
            reading = f"Busiest minute so far: {figures['busiest_own']} own requests, no limit set"
        return {**out, "figures": figures, "evidence": evidence, "limited": limited,
                "top_people": stats["people"], "reading": reading}
