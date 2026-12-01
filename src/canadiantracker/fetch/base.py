"""Interface implemented by the fetch backends."""

from __future__ import annotations

import abc
import decimal
from collections.abc import Mapping
from dataclasses import dataclass
from types import TracebackType

from canadiantracker import tjson

DEFAULT_TIMEOUT = 30.0


class FetchError(Exception):
    """Raised when no response could be obtained for a request."""


class FetcherUnavailableError(FetchError):
    """Raised when the fetcher can't send any request.  Retrying is pointless."""


class BudgetExhaustedError(FetcherUnavailableError):
    """Raised instead of sending a request exceeding the limits set on them."""


@dataclass
class Response:
    """The response to an HTTP request."""

    status_code: int
    text: str
    # The Retry-After header, if there is one and it can be read.
    retry_after: str | None = None

    @property
    def ok(self) -> bool:
        return self.status_code < 400

    @property
    def is_objection(self) -> bool:
        """Whether the status asks to slow down: too many requests, or a server
        in trouble."""
        return self.status_code == 429 or 500 <= self.status_code < 600

    def json(self) -> tjson.ObjVal:
        """Decode the body as a JSON object, with floating point numbers as
        Decimal.

        Raise ValueError if the body is not JSON, and TypeError if it is not an
        object."""
        return tjson.loads(self.text, tjson.ObjVal, parse_float=decimal.Decimal)


class Fetcher(abc.ABC):
    """Sends HTTP requests.

    Close the fetcher after use, or use it as a context manager."""

    @abc.abstractmethod
    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        """Send a GET request.  Raise FetchError on failure."""

    @abc.abstractmethod
    def post(
        self,
        url: str,
        headers: Mapping[str, str],
        body: dict[str, object],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        """Send a POST request, with `body` encoded as JSON.  Raise FetchError on
        failure."""

    def close(self) -> None:  # noqa: B027
        """Release the resources used by the fetcher."""

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
