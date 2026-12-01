"""Limit the rate of the requests."""

import random
import time
from collections.abc import Callable, Mapping

from canadiantracker.fetch.base import DEFAULT_TIMEOUT, Fetcher, Response

# Seconds between the starts of two requests, on average.
DEFAULT_REQUEST_INTERVAL = 2.0

# Each interval is picked at random within this fraction of the average.
_JITTER = 0.5


class ThrottledFetcher(Fetcher):
    """Sends the requests using another fetcher, spacing them out."""

    def __init__(self, fetcher: Fetcher, interval: float):
        """Start the requests `interval` seconds apart on average, or send them as
        they come if it is 0.  Closing this fetcher closes `fetcher`."""
        self._fetcher = fetcher
        self._interval = interval
        # Time before which the next request must not start.
        self._next_start: float | None = None

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        return self._send(lambda: self._fetcher.get(url, headers, timeout))

    def post(
        self,
        url: str,
        headers: Mapping[str, str],
        body: dict[str, object],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        return self._send(lambda: self._fetcher.post(url, headers, body, timeout))

    def close(self) -> None:
        self._fetcher.close()

    def _send(self, send: Callable[[], Response]) -> Response:
        """Wait until a request is allowed to start, then send it."""
        now = time.monotonic()
        if self._next_start is not None and now < self._next_start:
            time.sleep(self._next_start - now)
            now = self._next_start

        jitter = random.uniform(1 - _JITTER, 1 + _JITTER)
        self._next_start = now + self._interval * jitter

        return send()
