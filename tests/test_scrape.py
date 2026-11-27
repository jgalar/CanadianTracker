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
