"""
Request load: requests per person per minute, counted by the limiter itself (request_load.py), kept 30 days, and shown
to administrators beside the request limit.

Run (from agent/intelligence/tests):
    ..\\..\\..\\.venv\\Scripts\\python.exe -m unittest test_request_load -v
"""

import tempfile
import threading
import time
import unittest
from pathlib import Path

import helpers
from qeip.config import SETTINGS_FIELDS
from qeip.permissions import rule_for
from qeip.request_load import MINUTE, RequestCounter, RequestLoad
from qeip.store import Store
from qeip.web import ApiError, RateLimiter

DAY = 86400


class Clock:
    def __init__(self, at=1_000_000 * MINUTE + 5):
        self.at = at

    def __call__(self):
        return self.at


def raw(store):
    """Every stored row, read straight from the table (the tests' own view of it)."""
    cur = store._db.execute("SELECT * FROM request_minutes ORDER BY minute, person")
    return [dict(zip([c[0] for c in cur.description], row)) for row in cur.fetchall()]


class Wired:
    """A store, a counter on a limiter, and the view, all on one hand-moved clock."""

    def __init__(self, limit=3):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")
        self.clock = Clock()
        self.writes = []
        self.counter = RequestCounter(lambda rows: (self.writes.append(list(rows)), self.store.request_minutes_add(rows)),
                                      clock=self.clock)
        self.limit = limit
        self.limiter = RateLimiter(lambda: self.limit, clock=self.clock)
        self.limiter.counter = self.counter
        self.settings = type("S", (), {"get": lambda s, key: self.limit})()
        self.load = RequestLoad(self.store, self.settings, self.counter, clock=self.clock)

    def own(self, person, n=1):
        return [self.limiter.hit(person) for _ in range(n)]

    def background(self, person, n=1):
        return [self.limiter.hit(person, 4, True) for _ in range(n)]

    def close(self):
        self.store.close()
        self.tmp.cleanup()


class CountingTests(unittest.TestCase):
    def setUp(self):
        self.w = Wired(limit=3)
        self.addCleanup(self.w.close)

    def rows(self):
        self.w.counter.flush(everything=True)
        return {(r["person"], r["minute"]): (r["own"], r["background"], r["refused_own"], r["refused_background"])
                for r in raw(self.w.store)}

    def test_counts_per_kind_match_what_the_limiter_saw_including_refused(self):
        w = self.w
        seen = w.own("user:ann", 5) + w.background("user:ann", 14) + w.own("address:10.0.0.1", 2)
        refused = [s for s in seen if s is not None]
        minute = int(w.clock.at // MINUTE) * MINUTE
        got = self.rows()
        self.assertEqual(got[("user:ann", minute)], (5, 14, 2, 2), "arrivals per kind; refused are the part answered 429")
        self.assertEqual(got[("not signed in", minute)], (2, 0, 0, 0), "not signed in: one neutral person")
        self.assertEqual(len(refused), 4)
        w.own("address:10.9.9.9", 1)
        self.assertNotIn("10.", " ".join(p for p, _ in self.rows()), "no address in the stored people")
        self.assertEqual(sum(r[2] + r[3] for r in got.values()), len(refused))
        self.assertEqual(set(person for person, _ in got), {"user:ann", "not signed in"},
                         "a signed-in person keeps the limiter's user key; an address is never kept")
        self.assertNotIn("10.0.0.1", str(raw(w.store)))

    def test_requests_are_counted_when_the_limit_is_off_too(self):
        self.w.limit = 0
        self.w.own("user:bob", 4)
        self.assertEqual(self.rows()[("user:bob", int(self.w.clock.at // MINUTE) * MINUTE)], (4, 0, 0, 0))

    def test_one_write_per_person_minute_not_per_request_and_none_in_the_request_path(self):
        w = self.w
        w.own("user:ann", 3)
        w.background("user:ann", 8)
        w.own("user:bob", 2)
        w.clock.at += MINUTE
        w.own("user:ann")
        self.assertEqual(w.writes, [], "the request path only adds to memory: nothing is written by a request")
        self.assertTrue(w.counter.flush())
        self.assertEqual(len(w.writes), 1)
        self.assertEqual(sorted(r[0] for r in w.writes[0]), ["user:ann", "user:bob"], "two rows for 13 requests")
        w.own("user:ann", 2)
        self.assertTrue(w.counter.flush())
        self.assertEqual(len(w.writes), 1, "the open minute is not written")

    def test_a_failed_write_keeps_the_counts_and_never_fails_a_request(self):
        c = RequestCounter(lambda rows: 1 / 0, clock=self.w.clock)
        limiter = RateLimiter(lambda: 5, clock=self.w.clock)
        limiter.counter = c
        limiter.hit("user:ann")
        self.w.clock.at += MINUTE
        self.assertIsNone(limiter.hit("user:ann"), "the request is answered")
        self.assertFalse(c.flush(everything=True), "a failed write is reported")
        self.assertEqual(sum(v[0] for v in c._counts.values()), 2, "both counts are still held")

    def test_only_counts_are_stored(self):
        w = self.w
        w.own("user:ann")
        w.counter.flush(everything=True)
        cols = {r[1] for r in w.store._db.execute("PRAGMA table_info(request_minutes)")}
        self.assertEqual(cols, {"person", "minute", "own", "background", "refused_own", "refused_background"})
        stored = w.store._db.execute("SELECT * FROM request_minutes").fetchall()
        self.assertTrue(all(isinstance(v, (int, str)) for row in stored for v in row))
        self.assertNotIn("path", RequestCounter.note.__code__.co_varnames, "the counter is never given a path")

    def test_rows_older_than_the_retention_are_removed(self):
        w = self.w
        now = time.time()
        w.store.request_minutes_add([("user:old", int(now - 31 * DAY) // 60 * 60, 1, 0, 0, 0),
                                     ("user:new", int(now - 29 * DAY) // 60 * 60, 1, 0, 0, 0)])
        field = next(f for f in SETTINGS_FIELDS if f["key"] == "retention.request_minutes_days")
        self.assertEqual((field["default"], field["group"]), (30, "Retention"))
        self.assertEqual(w.store.prune_request_minutes(now - 30 * DAY), 1)
        self.assertEqual([r["person"] for r in raw(w.store)], ["user:new"])


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.w = Wired(limit=10)
        self.addCleanup(self.w.close)
        self.now = time.time()
        self.w.clock.at = self.now
        self.w.load.clock = self.w.clock

    def add(self, person, days_ago, own=0, background=0, refused_own=0, refused_background=0):
        minute = int((self.now - days_ago * DAY) // 60) * 60
        self.w.store.request_minutes_add([(person, minute, own, background, refused_own, refused_background)])

    def test_under_a_day_of_data_says_too_little_data(self):
        self.add("user:ann", 0.01, own=23)
        report = self.w.load.report()
        self.assertTrue(report["too_little"])
        self.assertEqual(report["reading"], "too little data yet")

    def test_the_figures_and_the_rows_behind_them(self):
        self.add("user:ann", 3, own=23, background=5)
        self.add("user:ann", 2, own=12, background=30, refused_own=2)
        self.add("user:bob", 1, own=4, background=45, refused_background=5)
        for i in range(17):                                   # quiet minutes pull the percentile down
            self.add("user:cy", 1 + i * 0.01, own=1)
        r = self.w.load.report(7)
        f = r["figures"]
        self.assertFalse(r["too_little"])
        self.assertEqual((f["busiest_own"], f["busiest_background"]), (23, 45))
        self.assertEqual(f["p95_own"], 12, "nearest rank over the 20 minutes with own requests: 19th of 20")
        self.assertEqual(f["p95_background"], 45)
        self.assertEqual(f["minutes_over_limit"], 3, "own above 10 (twice) and background above 40 (once)")
        self.assertEqual((f["refused_own"], f["refused_background"], f["refused"]), (2, 5, 7))
        self.assertEqual(r["reading"], "Busiest minute so far: 23 own requests, limit 10")
        self.assertEqual([x["own"] for x in r["evidence"]["busiest_own"][:2]], [23, 12])
        self.assertEqual(len(r["evidence"]["minutes_over_limit"]), 3)
        self.assertEqual(len(r["evidence"]["refused"]), 2)
        self.assertEqual([m["person"] for m in r["top_people"][:2]], ["user:ann", "user:bob"])
        self.assertEqual(r["top_people"][0]["peak_own"], 23)
        self.assertEqual(r["top_people"][1]["peak_background"], 45)
        for key in r["evidence"]:
            for row in r["evidence"][key]:
                self.assertEqual(set(row), {"person", "minute", "own", "background", "refused_own", "refused_background"})

    def test_the_period_is_respected(self):
        self.add("user:ann", 20, own=50)
        self.add("user:ann", 1, own=3)
        self.assertEqual(self.w.load.report(7)["figures"]["busiest_own"], 3)
        self.assertEqual(self.w.load.report(30)["figures"]["busiest_own"], 50)
        self.assertFalse(self.w.load.report(7)["too_little"], "the first row is 20 days old: enough history")

    def test_no_limit_set_is_said_and_no_minute_is_over(self):
        self.w.limit = 0
        self.add("user:ann", 3, own=90)
        self.add("user:ann", 1, own=1)
        r = self.w.load.report()
        self.assertIsNone(r["figures"]["minutes_over_limit"], "no limit set: not 0")
        self.assertEqual(r["evidence"]["minutes_over_limit"], [])
        self.assertEqual(r["reading"], "Busiest minute so far: 90 own requests, no limit set")

    def test_the_view_writes_nothing_and_reads_only_the_database(self):
        self.add("user:ann", 3, own=1)
        self.w.own("user:bob", 2)
        self.w.clock.at += MINUTE
        self.assertEqual(self.w.load.report()["person_minutes"], 1, "bob's minute is still in memory")
        self.assertEqual(self.w.writes, [], "a view never writes")

    def test_a_drill_down_says_when_it_is_limited(self):
        base = int(self.now // 60) * 60 - 2 * DAY
        self.w.store.request_minutes_add([(f"user:p{i}", base - i * 60, 5 + i, 0, 0, 0) for i in range(30)])
        r = self.w.load.report()
        self.assertEqual(len(r["evidence"]["busiest_own"]), 25)
        self.assertIn("busiest_own", r["limited"])
        self.assertNotIn("refused", r["limited"])
        self.assertEqual(r["evidence"]["busiest_own"][0]["own"], 34)

    def test_the_view_says_how_many_minutes_could_not_be_recorded(self):
        self.add("user:ann", 3, own=1)
        self.assertEqual(self.w.load.report()["not_recorded"], 0)
        self.w.counter.dropped = 7
        self.assertEqual(self.w.load.report()["not_recorded"], 7)


class WritingTests(unittest.TestCase):
    """The flusher, the cap, the back-off, shutdown, and a failed batch through the real store."""

    def setUp(self):
        self.w = Wired()
        self.addCleanup(self.w.close)

    def test_a_failure_part_way_through_a_batch_leaves_nothing_and_the_retry_counts_once(self):
        store = self.w.store
        rows = [(f"user:p{i}", 600 * i, 1, 2, 0, 0) for i in range(5)]
        real = store._x
        calls = []

        def flaky(name, params=None, **kw):
            calls.append(name)
            if len(calls) == 3:
                raise RuntimeError("disk full")
            return real(name, params, **kw)
        store._x = flaky
        with self.assertRaises(RuntimeError):
            store.request_minutes_add(rows)
        store._x = real
        store._db.commit()                                  # a later commit by anything else
        self.assertEqual(raw(store), [], "the two rows written before the failure were rolled back")
        store.request_minutes_add(rows)                     # the retry, whole
        self.assertEqual([(r["person"], r["own"], r["background"]) for r in raw(store)],
                         [(f"user:p{i}", 1, 2) for i in range(5)], "each person-minute exactly once")

    def test_the_counter_retries_a_failed_batch_without_double_counting(self):
        w = self.w
        real = w.store.request_minutes_add
        fail = [True]

        def write(rows):
            if fail[0]:
                raise RuntimeError("busy")
            return real(rows)
        w.counter.write = write
        w.own("user:ann", 2)
        w.clock.at += MINUTE
        self.assertFalse(w.counter.flush())
        fail[0] = False
        self.assertTrue(w.counter.flush())
        self.assertTrue(w.counter.flush())
        self.assertEqual([(r["person"], r["own"]) for r in raw(w.store)], [("user:ann", 2)])

    def test_batches_are_small(self):
        w = self.w
        sizes = []
        c = RequestCounter(lambda rows: sizes.append(len(rows)), clock=w.clock, batch=3)
        for i in range(8):
            c.note(f"user:p{i}", False, False)
        w.clock.at += MINUTE
        self.assertTrue(c.flush())
        self.assertEqual(sizes, [3, 3, 2])

    def test_memory_is_capped_and_the_dropped_minutes_are_counted(self):
        w = self.w
        c = RequestCounter(lambda rows: 1 / 0, clock=w.clock, cap=10)
        for i in range(10):
            w.clock.at = 1_000_000 * MINUTE + i * MINUTE
            c.note(f"user:p{i}", False, False)
        self.assertEqual(c.dropped, 0)
        w.clock.at += MINUTE
        c.note("user:new", False, False)                    # the 11th: over the cap
        self.assertLessEqual(len(c._counts), 10)
        self.assertGreaterEqual(c.dropped, 2)
        self.assertNotIn(("user:p0", 1_000_000 * MINUTE), c._counts, "the oldest went first")
        self.assertIn(("user:new", int(w.clock.at // MINUTE) * MINUTE), c._counts)
        w.clock.at += 5 * MINUTE
        c.flush()
        self.assertLessEqual(len(c._counts), 10, "a failed put-back stays under the cap too")

    def test_the_wait_doubles_while_writes_fail_up_to_a_limit_and_resets_when_one_works(self):
        c = RequestCounter(lambda rows: None, interval=10)
        delay, seen = 10, []
        for _ in range(8):
            delay = c.next_delay(delay, False)
            seen.append(delay)
        self.assertEqual(seen[:3], [20, 40, 80])
        self.assertEqual(seen[-1], 300)
        self.assertEqual(c.next_delay(300, True), 10)

    def test_shutdown_writes_what_is_in_memory_and_one_flusher_runs(self):
        w = self.w
        c = RequestCounter(w.store.request_minutes_add, clock=w.clock, interval=3600)
        before = [t for t in threading.enumerate() if t.name == "request-count-flusher"]
        first = c.start()
        self.assertIs(c.start(), first, "a second start is the same flusher")
        mine = [t for t in threading.enumerate() if t.name == "request-count-flusher"]
        self.assertEqual(len(mine) - len(before), 1)
        c.note("user:ann", False, False)                    # the open minute
        self.assertEqual(raw(w.store), [])
        c.stop()
        self.assertFalse(first.is_alive(), "the flusher ended with the app")
        self.assertEqual([(r["person"], r["own"]) for r in raw(w.store)], [("user:ann", 1)])

    def test_the_flusher_writes_ended_minutes_by_itself(self):
        w = self.w
        c = RequestCounter(w.store.request_minutes_add, clock=w.clock, interval=0.05)
        c.note("user:ann", False, False)
        w.clock.at += MINUTE
        c.start()
        try:
            end = time.time() + 5
            while time.time() < end and not raw(w.store):
                time.sleep(0.05)
        finally:
            c.stop()
        self.assertEqual(len(raw(w.store)), 1)

    def test_the_platform_starts_and_stops_the_flusher(self):
        with helpers.temp_repo() as paths:
            from qeip.api import Platform
            p = Platform(paths, start_threads=True)
            flusher = p.request_counter._flusher
            try:
                self.assertTrue(flusher is not None and flusher.is_alive())
                p.request_counter.note("user:ann", False, False)
            finally:
                p.close()
            self.assertFalse(flusher.is_alive())

    def test_migration_15_runs_twice_on_an_existing_database(self):
        from qeip import store as store_mod
        store = self.w.store
        store.request_minutes_add([("user:ann", 600, 1, 0, 0, 0)])
        store_mod._m14_request_minutes(store._db)
        store_mod._m14_request_minutes(store._db)
        self.assertEqual(len(raw(store)), 1, "the rows survive")
        again = Store(Path(self.w.tmp.name) / "db.sqlite")
        try:
            self.assertEqual(again.schema_version(), store_mod.SCHEMA_VERSION)
            self.assertEqual(len(raw(again)), 1)
        finally:
            again.close()

    def test_housekeeping_clean_removes_rows_older_than_the_retention(self):
        with helpers.temp_repo() as paths:
            from qeip.api import Platform
            p = Platform(paths, start_threads=False)
            try:
                now = time.time()
                p.store.request_minutes_add([("user:old", int(now - 31 * DAY) // 60 * 60, 1, 0, 0, 0),
                                             ("user:new", int(now - 29 * DAY) // 60 * 60, 1, 0, 0, 0)])
                report = p.housekeeping.clean()
                self.assertEqual(report["removed"].get("request_minutes"), 1)
                self.assertEqual([r["person"] for r in raw(p.store)], ["user:new"])
                p.settings.save({"retention.request_minutes_days": 1})
                p.store.request_minutes_add([("user:two", int(now - 2 * DAY) // 60 * 60, 1, 0, 0, 0)])
                self.assertEqual(p.housekeeping.clean()["removed"].get("request_minutes"), 2)
                self.assertEqual(raw(p.store), [])
            finally:
                p.close()


class PortalTests(unittest.TestCase):
    def test_only_a_platform_administrator_sees_it_and_the_portal_counts_what_it_limits(self):
        from test_access_control import Portal
        with helpers.temp_repo() as paths:
            helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
            portal = Portal(paths)
            try:
                admin = portal.first_admin()
                member = portal.user(admin, "mia", None)
                self.assertEqual(rule_for("GET", "/api/request-load"), "platform")
                self.assertEqual(portal.call("/api/request-load", cookie=member)[0], 403)
                self.assertEqual(portal.call("/api/request-load")[0], 401)
                for _ in range(3):
                    portal.call("/api/context", cookie=admin)
                portal.call("/api/context", cookie=admin, headers={"X-QEIP-Background": "1"})
                portal.call("/", cookie=admin)                      # a page: not counted
                portal.p.request_counter.flush(everything=True)      # the open minute is written when it ends
                status, body, _ = portal.call("/api/request-load?days=1", cookie=admin)
                self.assertEqual(status, 200, body)
                row = next(r for r in body["evidence"]["busiest_own"] if r["person"] == "user:ann")
                self.assertGreaterEqual(row["own"], 3)
                self.assertEqual(row["background"], 1)
                self.assertTrue(body["too_little"])
                self.assertNotIn("/api/", str(body), "no path in what is shown")
                for days, want in (("0", 1), ("99999", 3650), ("30", 30)):
                    self.assertEqual(portal.call(f"/api/request-load?days={days}", cookie=admin)[1]["days"], want)
                self.assertEqual(portal.call("/api/request-load?days=abc", cookie=admin)[0], 400)
            finally:
                portal.close()

    def test_a_request_from_nobody_signed_in_leaves_no_address_behind(self):
        from test_access_control import Portal
        with helpers.temp_repo() as paths:
            helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
            portal = Portal(paths)
            try:
                portal.call("/api/context")
                portal.call("/api/context", headers={"X-QEIP-Background": "1"})
                portal.p.request_counter.flush(everything=True)
                rows = raw(portal.p.store)
                self.assertTrue(rows)
                self.assertEqual({r["person"] for r in rows}, {"not signed in"})
                self.assertNotIn("127.0.0.1", str(rows))
            finally:
                portal.close()


if __name__ == "__main__":
    unittest.main()
