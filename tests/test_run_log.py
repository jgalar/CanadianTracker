import json
import logging
import os
import pathlib

import pytest
from typer.testing import CliRunner

from canadiantracker import fetch, storage, triangle
from canadiantracker.cli import cli, run_log


def _create_database(directory: pathlib.Path) -> str:
    path = str(directory / "inventory.db")
    storage.create_database(path)
    repository = storage.ProductRepository(path)
    product = repository.add_product("1234567P", "Hello", False, "/p").product
    repository.add_sku(product, "7654321", None)
    repository.commit()
    return path


def _read_log(db_path: str) -> str:
    (path,) = run_log.directory(db_path).iterdir()
    return path.read_text()


def _fake_prices(monkeypatch: pytest.MonkeyPatch, response: fetch.Response):
    def send(*args: object, **kwargs: object) -> fetch.Response:
        return response

    monkeypatch.setattr(fetch.CurlFetcher, "get", send)
    monkeypatch.setattr(fetch.CurlFetcher, "post", send)
    monkeypatch.setattr(triangle.time, "sleep", lambda delay: None)


def _scrape_prices(db_path: str, *options: str) -> int:
    args = ["--request-interval", "0", *options]
    args += ["scrape", "prices", "--db-path", db_path]
    return CliRunner().invoke(cli, args).exit_code


def test_run_log(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    sku = {"code": "7654321", "currentPrice": {"value": 12}}
    _fake_prices(monkeypatch, fetch.Response(200, json.dumps({"skus": [sku]})))
    db_path = _create_database(tmp_path)
    level = logging.getLogger("canadiantracker").level

    assert _scrape_prices(db_path) == 0

    log = _read_log(db_path)
    for text in (
        "Options: ",
        "Sending POST",
        "Got status code 200",
        "7654321 $12.00",
        "Sample of SKU 7654321: price=12",
        "Summary: scrape completed",
        "Committed the changes",
        "Command ended successfully",
    ):
        assert text in log

    # Nothing is left behind.
    assert logging.getLogger("canadiantracker").level == level
    for log in (logging.getLogger("canadiantracker"), run_log.transcript):
        files = [
            h.baseFilename for h in log.handlers if isinstance(h, logging.FileHandler)
        ]
        assert not any(f.endswith(".ct.log") for f in files)


def test_run_log_failed_requests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    _fake_prices(monkeypatch, fetch.Response(418, "I am a teapot"))
    db_path = _create_database(tmp_path)

    assert _scrape_prices(db_path) == 0

    log = _read_log(db_path)
    assert "Response body: I am a teapot" in log
    assert "Failed to get the price of the SKUs 7654321: got status code 418" in log


@pytest.mark.parametrize(
    "error, expected",
    [
        (RuntimeError("Boom"), "Traceback"),
        (KeyboardInterrupt(), "Command interrupted"),
        (fetch.FetcherUnavailableError("No browser"), "Command failed: No browser"),
    ],
)
def test_run_log_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    error: BaseException,
    expected: str,
):
    def inventory(*args: object, **kwargs: object):
        raise error

    monkeypatch.setattr(triangle, "ProductInventory", inventory)
    db_path = _create_database(tmp_path)

    result = CliRunner().invoke(
        cli, ["scrape", "products", "--no-skus", "--db-path", db_path]
    )

    assert result.exit_code != 0
    assert expected in _read_log(db_path)


def test_no_run_log(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    _fake_prices(monkeypatch, fetch.Response(200, '{"skus": []}'))
    db_path = _create_database(tmp_path)

    assert _scrape_prices(db_path, "--no-run-log") == 0

    assert not run_log.directory(db_path).exists()


def test_old_run_logs(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    _fake_prices(monkeypatch, fetch.Response(200, '{"skus": []}'))
    db_path = _create_database(tmp_path)
    log_dir = run_log.directory(db_path)
    log_dir.mkdir()
    old_time = 1_000_000_000
    for name in ("old.ct.log", "recent.ct.log", "other"):
        (log_dir / name).touch()
        if name != "recent.ct.log":
            os.utime(log_dir / name, (old_time, old_time))

    assert _scrape_prices(db_path) == 0

    names = {p.name for p in log_dir.iterdir()}
    assert len(names) == 3
    assert {"recent.ct.log", "other"} < names
