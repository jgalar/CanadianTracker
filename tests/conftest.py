import pytest

from canadiantracker import fetch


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
