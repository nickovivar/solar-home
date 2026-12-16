"""Minimal InfluxDB v2 writer."""

from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request

BATCH_SIZE = 2000
ATTEMPTS = 4


class WriteError(Exception):
    """InfluxDB did not accept the points."""


class Writer:
    def __init__(self, url, org, bucket, token, *, opener=urllib.request.urlopen, sleep=time.sleep):
        query = urllib.parse.urlencode({"org": org, "bucket": bucket, "precision": "s"})
        self._url = f"{url.rstrip('/')}/api/v2/write?{query}"
        self._token = token
        self._opener = opener
        self._sleep = sleep

    def write(self, lines: list[str]) -> None:
        for start in range(0, len(lines), BATCH_SIZE):
            self._post("\n".join(lines[start : start + BATCH_SIZE]).encode())

    def _post(self, body: bytes) -> None:
        last = ""
        for attempt in range(ATTEMPTS):
            if attempt:
                self._sleep(2**attempt)
            request = urllib.request.Request(
                self._url,
                data=body,
                method="POST",
                headers={
                    "Authorization": f"Token {self._token}",
                    "Content-Type": "text/plain; charset=utf-8",
                },
            )
            try:
                with self._opener(request, timeout=15):
                    return
            except urllib.error.HTTPError as error:
                last = f"HTTP {error.code}"
                if error.code < 500 and error.code != 429:
                    break
            except OSError as error:
                last = type(error).__name__
        raise WriteError(f"InfluxDB write failed: {last}")


class DryRunWriter:
    """Counts points without sending them anywhere."""

    def __init__(self):
        self.lines: list[str] = []

    def write(self, lines: list[str]) -> None:
        self.lines.extend(lines)
