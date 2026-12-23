"""NEW-197: a stream whose caller has gone ends quietly whether the headers or a chunk fail to be written, and its
chunk source is closed either way (a live stream gives its place back)."""
import unittest

import helpers  # noqa: F401  (puts qeip on the path)
from qeip import web


class Gone:
    def __init__(self, fail_after):
        self.writes, self.fail_after = 0, fail_after

    def write(self, data):
        self.writes += 1
        if self.writes > self.fail_after:
            raise BrokenPipeError("the caller has gone")

    def flush(self):
        pass


class Source:
    def __init__(self):
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        return "data: 1\n\n"

    def close(self):
        self.closed = True


class StreamClientGoneTests(unittest.TestCase):
    def handler(self, fail_after):
        cls = web.make_handler(web.Router(), ".").__mro__[0]
        h = cls.__new__(cls)
        h.wfile, h.command, h.request_version, h.requestline, h.client_address = Gone(fail_after), "GET", "HTTP/1.1", "GET / HTTP/1.1", ("127.0.0.1", 1)
        h._headers_buffer, h._status = [], 0
        h.log_request = lambda *a, **k: None
        return h

    def test_the_headers_failing_ends_the_stream_quietly_and_closes_the_source(self):
        source = Source()
        h = self.handler(fail_after=0)                       # the very first write (the headers) fails
        h._stream(web.Stream(source))                        # raises nothing
        self.assertTrue(source.closed)
        self.assertTrue(h.close_connection)

    def test_a_chunk_failing_ends_the_stream_quietly_and_closes_the_source(self):
        source = Source()
        h = self.handler(fail_after=1)                       # the headers go out, the first chunk fails
        h._stream(web.Stream(source))
        self.assertTrue(source.closed)


if __name__ == "__main__":
    unittest.main()
