import contextlib
import unittest
import urllib.error

from solar_monitor.influx import BATCH_SIZE, WriteError, Writer


class WriterTest(unittest.TestCase):
    def writer(self, replies):
        self.requests = []

        def opener(request, timeout):
            self.requests.append(request)
            reply = replies.pop(0) if replies else None
            if reply:
                raise reply
            return contextlib.nullcontext()

        return Writer("http://db/", "o", "b", "TOKEN", opener=opener, sleep=lambda s: None)

    def http_error(self, code):
        return urllib.error.HTTPError("http://db", code, "x", {}, None)

    def test_batches_with_second_precision(self):
        self.writer([]).write(["l"] * (BATCH_SIZE + 1))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(
            self.requests[0].full_url, "http://db/api/v2/write?org=o&bucket=b&precision=s"
        )

    def test_retries_outages_but_not_rejections(self):
        self.writer([self.http_error(503), OSError()]).write(["l"])
        self.assertEqual(len(self.requests), 3)
        with self.assertRaises(WriteError) as caught:
            self.writer([self.http_error(401)]).write(["l"])
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn("TOKEN", str(caught.exception))
