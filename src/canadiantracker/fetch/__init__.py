"""Send HTTP requests to the retailer, using one of several backends."""

from canadiantracker.fetch.base import (
    Fetcher,
    FetchError,
    FetcherUnavailableError,
    Response,
)
from canadiantracker.fetch.chromium import ChromiumFetcher
from canadiantracker.fetch.curl import CurlFetcher

__all__ = [
    "ChromiumFetcher",
    "CurlFetcher",
    "FetchError",
    "Fetcher",
    "FetcherUnavailableError",
    "Response",
]
