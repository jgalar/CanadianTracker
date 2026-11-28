import decimal
import pathlib
import sqlite3

import pytest
from typer.testing import CliRunner

from canadiantracker import storage
from canadiantracker.cli import cli


@pytest.fixture
def db_path(tmp_path: pathlib.Path) -> str:
    """A database with five products, the first having a SKU and a price."""
    path = str(tmp_path / "inventory.db")
    storage.create_database(path)
    repository = storage.ProductRepository(path)
    for i in range(5):
        result = repository.add_product(f"000000{i}P", f"[bold] {i}", False, "/p")
        if i == 0:
            repository.add_sku(result.product, "1234567", "123-4567-0")
            repository.add_product_price_sample(
                "1234567", decimal.Decimal("9.99"), False, "payload", False
            )
    repository.commit()
    return path


@pytest.mark.parametrize(
    "limit, offset, from_end, indexes",
    [
        (0, 0, False, [1, 2, 3, 4, 5]),
        (2, 0, False, [1, 2]),
        (2, 4, False, [5]),
        (2, 9, False, []),
        (0, 3, False, [4, 5]),
        (2, 0, True, [4, 5]),
        (2, 4, True, [1]),
        (2, 9, True, []),
        (0, 3, True, [1, 2]),
    ],
)
def test_read(
    db_path: str, limit: int, offset: int, from_end: bool, indexes: list[int]
):
    data = storage.DatabaseReader(db_path).read(
        "products_static", limit, offset, from_end
    )

    assert [row[0] for row in data.rows] == indexes
    assert data.total == 5
    if indexes:
        assert data.first_row == indexes[0] - 1


def test_read_values_as_stored(db_path: str):
    data = storage.DatabaseReader(db_path).read("samples")
    row = dict(zip((c.name for c in data.columns), data.rows[0]))

    assert row["price_cents"] == 999
    assert row["in_promo"] == 0
    assert isinstance(row["sample_time"], str)


def test_reader_does_not_modify(db_path: str):
    def dump() -> list[str]:
        # The bytes of the file can change: the changes of the fixture get moved
        # to it from the write-ahead log when its connection is closed.
        connection = sqlite3.connect(db_path)
        lines = list(connection.iterdump())
        connection.close()
        return lines

    before = dump()

    result = CliRunner().invoke(cli, ["db", "products", "--db-path", db_path])

    assert result.exit_code == 0
    assert dump() == before


@pytest.mark.parametrize(
    "command",
    ["tables", "products", "skus", "samples", "categories", "product-categories"],
)
def test_commands(db_path: str, command: str):
    result = CliRunner().invoke(cli, ["db", command, "--db-path", db_path])

    assert result.exit_code == 0, result.output
    assert "rows" in result.output


def test_output(db_path: str):
    output = CliRunner().invoke(cli, ["db", "products", "--db-path", db_path]).output

    # Not interpreted as markup.
    assert "[bold] 4" in output
    assert "NULL" in output
    assert "rows 1-5 of 5" in output


@pytest.mark.parametrize("show", [False, True])
def test_raw_payload(db_path: str, show: bool):
    args = ["db", "samples", "--db-path", db_path]
    if show:
        args.append("--raw-payload")

    output = CliRunner().invoke(cli, args).output

    assert ("payload" in output) == show


@pytest.mark.parametrize("contents", [None, b"", b"not a database" * 100])
def test_unusable_database(tmp_path: pathlib.Path, contents: bytes | None):
    path = tmp_path / "inventory.db"
    if contents is not None:
        path.write_bytes(contents)

    result = CliRunner().invoke(cli, ["db", "tables", "--db-path", str(path)])

    assert result.exit_code == 1
    assert result.output.startswith("Error: ")
    assert path.exists() == (contents is not None)
