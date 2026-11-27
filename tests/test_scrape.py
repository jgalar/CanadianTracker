import decimal
import pathlib
from collections.abc import Iterator

import pytest
from click.testing import CliRunner

from canadiantracker import triangle
from canadiantracker.cli import cli


@pytest.mark.parametrize("interrupt", [False, True])
def test_failed_products_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, interrupt: bool
):
    def inventory(*args: object, **kwargs: object) -> Iterator[triangle.Product]:
        bad = triangle.Product("123X", "Bad", False, "/bad")
        yield bad
        yield triangle.Product("1234567P", "Good", False, "/good")
        # The same product, listed in another category.
        yield bad
        if interrupt:
            raise KeyboardInterrupt

    monkeypatch.setattr(triangle, "ProductInventory", inventory)
    db_path = str(tmp_path / "inventory.db")
    result = CliRunner().invoke(cli, ["scrape", "products", "--db-path", db_path])

    assert result.exit_code == (1 if interrupt else 0)
    summary = result.output.split("Failed to add 1 product(s):")[1]
    assert summary.count("code=`123X`") == 1
    assert "1234567P" not in summary


@pytest.mark.parametrize("interrupt", [False, True])
def test_products_stats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, interrupt: bool
):
    price = decimal.Decimal("10")

    def product(name: str) -> triangle.Product:
        sku = triangle.Sku("7654321", "765-4321-0")
        return triangle.Product(
            "1234567P", name, False, "/p", False, sku, price, in_promo=True
        )

    def inventory(*args: object, **kwargs: object) -> Iterator[triangle.Product]:
        yield product(name)
        # The same product, listed in another category.
        yield product(name)
        if interrupt:
            raise KeyboardInterrupt

    monkeypatch.setattr(triangle, "ProductInventory", inventory)
    db_path = str(tmp_path / "inventory.db")
    args = ["scrape", "products", "--db-path", db_path]
    outcome = "interrupted" if interrupt else "completed"

    name = "Old"
    output = CliRunner().invoke(cli, args).output
    assert f"Summary: scrape {outcome}" in output
    for line in (
        "Entries listed: 2",
        "repeats: 1",
        "Distinct products recorded: 1",
        "new: 1",
        "first price: 1",
        "on sale: 1",
        "Samples added: 2",
        "Products: 1 (+1)",
        "Price samples: 2 (+2)",
    ):
        assert f"  {line}\n" in output

    name = "New"
    price = decimal.Decimal("8")
    output = CliRunner().invoke(cli, args).output
    for line in (
        "already known, updated: 1",
        "already known: 1",
        "decreased: 1",
        "Products: 1 (+0)",
    ):
        assert f"  {line}\n" in output
    assert "name: 1," in output
