"""
Requests first (NEW-198): the portal's background work gives way while a request is being answered.

Why: Python runs one thread at a time. A request mostly reads files, and each read lets another thread run; a
background thread busy in a long loop (the element catalog read ahead after a start, a crawl's graph, health index
or step words made ahead) then keeps running until it is made to let go - a few milliseconds each time, more on
Windows - so every file read of the request waits that long. Measured: 3,000 file look-ups take 0.02 s alone and
about 10-30 s beside one busy thread; the map's first load after a restart took 47-94 s instead of 1-2 s.

    answering()   wraps one request (web.py): while any is open, give_way() waits. A request that stays open as a
                  stream (the live events) leaves at once with leave(): it is not being worked on.
    give_way()    waits, without holding the interpreter, until no request is being answered - at most MAX_WAIT_S
                  per call. A no-op in a request's own thread (a request that builds the same thing itself never
                  waits for itself).
    Way()         what every background loop uses between units of work (a build's pages, the clean-up's steps, a
                  task's start, a schedule's check): `way = Way()` once, `way()` per unit. It gives way like
                  give_way(), but within TOTAL_WAIT_S for the whole piece of work: a portal that is never idle
                  delays a 2,000-page build by that much at most, then the build only lets a request in at each
                  unit (NEW-218).
"""

import threading

MAX_WAIT_S = 5.0                # one give_way() waits at most this long
TOTAL_WAIT_S = 30.0             # one piece of background work (a Way) waits at most this long in all (NEW-218)

_idle = threading.Condition()
_open = 0                       # requests being answered now
_mine = threading.local()       # .request: this thread is answering a request


class _Answer:
    def __init__(self):
        self.counted = False
        self.before = False

    def __enter__(self):
        global _open
        with _idle:
            _open += 1
        self.counted = True
        self.before = getattr(_mine, "request", False)
        _mine.request = True
        return self

    def leave(self):
        """No longer counted as being answered (a stream kept open): background work goes on."""
        global _open
        if not self.counted:
            return
        self.counted = False
        with _idle:
            _open -= 1
            if not _open:
                _idle.notify_all()

    def __exit__(self, *exc):
        self.leave()
        _mine.request = self.before
        return False


def answering():
    """with answering() as answer: one request being answered (answer.leave() for a stream kept open)."""
    return _Answer()


def answering_now():
    """How many requests are being answered now."""
    return _open


def give_way(max_wait=None):
    """Waits while a request is being answered (at most MAX_WAIT_S); the seconds waited. Background loops call it
    between items; in a request's own thread it returns at once."""
    if getattr(_mine, "request", False) or not _open:
        return 0.0
    import time
    started = time.perf_counter()
    with _idle:
        _idle.wait_for(lambda: not _open, timeout=MAX_WAIT_S if max_wait is None else max_wait)
    return time.perf_counter() - started


class Way:
    """One piece of background work's way of giving way: call it between units of work; the seconds waited in all
    never pass `total` (TOTAL_WAIT_S), whatever the request load. Once spent it still hands the interpreter on."""

    def __init__(self, total=None, each=None):
        self.left = TOTAL_WAIT_S if total is None else total
        self.each = MAX_WAIT_S if each is None else each

    def __call__(self):
        import time
        if self.left <= 0:
            time.sleep(0)                   # budget spent: no waiting, a request already waiting still gets in
            return 0.0
        waited = give_way(min(self.each, self.left))
        self.left -= waited
        return waited
