"""Limit the requests and their rate, and slow down when the server objects."""

import datetime
import email.utils
import json
import logging
import random
import time
from collections.abc import Callable, Mapping

from canadiantracker.fetch.base import (
    DEFAULT_TIMEOUT,
    BudgetExhaustedError,
    Fetcher,
    Response,
)

logger = logging.getLogger(__name__)

# Seconds between the starts of two requests, on average.
DEFAULT_REQUEST_INTERVAL = 2.0

# Each interval is picked at random within this fraction of the average.
_JITTER = 0.5

# Seconds to wait after a first objection.  The wait doubles with each further
# objection in a row, up to the maximum.
_FIRST_BACKOFF = 10.0
_MAX_BACKOFF = 600.0
# Longest wait that a Retry-After header can ask for.
_MAX_RETRY_AFTER = 3600.0
# Characters logged of the body of a response.
_MAX_LOGGED_BODY = 10_000


def _parse_retry_after(value: str) -> float | None:
    """Return the seconds to wait given by a Retry-After header, which holds
    either that number or a date.  Return None if it holds neither."""
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(value)

    try:
        date = email.utils.parsedate_to_datetime(value)
    except ValueError:
        return None

    if date.tzinfo is None:
        date = date.replace(tzinfo=datetime.timezone.utc)

    now = datetime.datetime.now(datetime.timezone.utc)
    return max((date - now).total_seconds(), 0.0)


class ThrottledFetcher(Fetcher):
    """Sends the requests using another fetcher, spacing them out.

    After a response objecting to the requests (see Response.is_objection), wait
    longer before the next one: progressively longer if the objections go on, and
    at least as long as the response asks for."""

    def __init__(
        self,
        fetcher: Fetcher,
        interval: float,
        max_requests: int = 0,
        max_duration: float = 0,
    ):
        """Start the requests `interval` seconds apart on average, or, if it is 0,
        only wait after objections.  Closing this fetcher closes `fetcher`.

        Unless they are 0, send at most `max_requests` requests, and start none
        `max_duration` seconds or more from now.  Raise BudgetExhaustedError
        instead of sending the others, without waiting."""
        self._fetcher = fetcher
        self._interval = interval
        self._max_requests = max_requests
        self._num_requests = 0
        self._deadline = time.monotonic() + max_duration if max_duration else None
        # Time before which the next request must not start.
        self._next_start: float | None = None
        # Latest responses in a row objecting to the requests.
        self._num_objections = 0

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        return self._send(
            f"GET {url}", lambda: self._fetcher.get(url, headers, timeout)
        )

    def post(
        self,
        url: str,
        headers: Mapping[str, str],
        body: dict[str, object],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        return self._send(
            f"POST {url} {json.dumps(body)}",
            lambda: self._fetcher.post(url, headers, body, timeout),
        )

    def close(self) -> None:
        self._fetcher.close()

    def _send(self, description: str, send: Callable[[], Response]) -> Response:
        """Wait until a request is allowed to start, then send it."""
        if self._max_requests and self._num_requests >= self._max_requests:
            raise BudgetExhaustedError(
                f"Reached the limit of {self._max_requests} request(s)"
            )

        now = time.monotonic()
        start = now
        if self._next_start is not None:
            start = max(now, self._next_start)

        if self._deadline is not None and start >= self._deadline:
            raise BudgetExhaustedError("Reached the time limit")

        if start > now:
            time.sleep(start - now)
            now = start

        self._num_requests += 1
        jitter = random.uniform(1 - _JITTER, 1 + _JITTER)
        self._next_start = now + self._interval * jitter

        logger.debug(f"Sending {description}")
        try:
            response = send()
        except Exception as e:
            logger.debug(f"No response after {time.monotonic() - now:.2f} s: {e}")
            raise

        logger.debug(
            f"Got status code {response.status_code}, {len(response.text)} "
            f"characters, after {time.monotonic() - now:.2f} s"
        )
        # Keep what could tell why the request failed.
        if not response.ok:
            logger.debug(f"Response body: {response.text[:_MAX_LOGGED_BODY]}")

        if response.is_objection:
            self._back_off(response)
        else:
            self._num_objections = 0

        return response

    def _back_off(self, response: Response):
        """Delay the next request because of the objection `response`."""
        self._num_objections += 1
        # Limit the exponent, the number of objections being unbounded.
        delay = min(
            _FIRST_BACKOFF * 2 ** min(self._num_objections - 1, 16), _MAX_BACKOFF
        )
        if response.retry_after is not None:
            retry_after = _parse_retry_after(response.retry_after)
            if retry_after is not None:
                delay = max(delay, min(retry_after, _MAX_RETRY_AFTER))

        logger.warning(
            f"Got status code {response.status_code}, waiting {delay:.0f} seconds "
            "before the next request"
        )

        next_start = time.monotonic() + delay
        if self._next_start is None or next_start > self._next_start:
            self._next_start = next_start
