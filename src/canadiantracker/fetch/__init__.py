"""Send HTTP requests to the retailer, using one of several backends."""

from canadiantracker.fetch.base import (
    Fetcher,
    FetchError,
    FetcherUnavailableError,
    Response,
)
from canadiantracker.fetch.chromium import ChromiumFetcher
from canadiantracker.fetch.curl import CurlFetcher
from canadiantracker.fetch.throttle import DEFAULT_REQUEST_INTERVAL, ThrottledFetcher

__all__ = [
    "ChromiumFetcher",
    "CurlFetcher",
    "DEFAULT_REQUEST_INTERVAL",
    "FetchError",
    "Fetcher",
    "FetcherUnavailableError",
    "Response",
    "ThrottledFetcher",
]
