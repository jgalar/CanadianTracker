import datetime

import pytest

from canadiantracker import fetch, storage


@pytest.fixture(autouse=True)
def isolated_from_environment(monkeypatch: pytest.MonkeyPatch):
    """Keep the tests from sending requests to the retailer, or being affected by
    the environment."""
    for name in (
        "CT_DB_PATH",
        "CT_FETCH_BACKEND",
        "CT_CHROMIUM_PROFILE",
        "CT_REQUEST_INTERVAL",
        "CT_RUN_LOG",
    ):
        monkeypatch.delenv(name, raising=False)

    def no_request(*args: object, **kwargs: object) -> fetch.Response:
        raise fetch.FetcherUnavailableError("Requests are not allowed in tests")

    for fetcher in (fetch.CurlFetcher, fetch.ChromiumFetcher):
        monkeypatch.setattr(fetcher, "get", no_request)
        monkeypatch.setattr(fetcher, "post", no_request)


@pytest.fixture(autouse=True)
def advancing_clock(monkeypatch: pytest.MonkeyPatch):
    """Make the time of each price sample one second later than the previous one,
    as a SKU can't have two samples in the same second.  They start at midnight,
    to be before the times of the other records of the tests."""
    now = datetime.datetime.combine(datetime.date.today(), datetime.time.min)

    def tick() -> datetime.datetime:
        nonlocal now
        now += datetime.timedelta(seconds=1)
        return now

    monkeypatch.setattr(storage, "_now", tick)
