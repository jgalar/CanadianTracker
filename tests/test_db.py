import decimal
import pathlib
import shlex
import sqlite3

import pytest
from typer.testing import CliRunner

from canadiantracker import frontend, storage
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
                "1234567", decimal.Decimal("9.99"), False, False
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


@pytest.mark.parametrize("contents", [None, b"", b"not a database" * 100])
def test_unusable_database(tmp_path: pathlib.Path, contents: bytes | None):
    path = tmp_path / "inventory.db"
    if contents is not None:
        path.write_bytes(contents)

    result = CliRunner().invoke(cli, ["db", "tables", "--db-path", str(path)])

    assert result.exit_code == 1
    assert result.output.startswith("Error: ")
    assert path.exists() == (contents is not None)


@pytest.mark.parametrize(
    "arguments, indexes, total",
    [
        ({"where": '"index" > 3'}, [4, 5], 2),
        ({"where": "code = '0000001P' OR code = '0000003P'"}, [2, 4], 2),
        # Not mistaken for query parameters, comments nor format strings.
        ({"where": "name != ' :x %s' -- all"}, [1, 2, 3, 4, 5], 5),
        ({"order_by": "code DESC -- reversed"}, [5, 4, 3, 2, 1], 5),
        # The primary key orders the equal rows.
        ({"order_by": "url"}, [1, 2, 3, 4, 5], 5),
        ({"where": '"index" > 1', "order_by": "code DESC", "limit": 2}, [5, 4], 4),
        (
            {"order_by": "code DESC", "limit": 2, "from_end": True},
            [2, 1],
            5,
        ),
    ],
)
def test_read_query(db_path: str, arguments: dict, indexes: list[int], total: int):
    data = storage.DatabaseReader(db_path).read("products_static", **arguments)

    assert [row[0] for row in data.rows] == indexes
    assert data.total == total


@pytest.mark.parametrize(
    "option, value, error",
    [
        ("--where", "nope = 1", "no such column: nope"),
        ("--where", "1; DELETE FROM skus", "syntax error"),
        ("--where", "code = ?", "bindings"),
        ("--order-by", "nope", "no such column: nope"),
        ("--order-by", "code; DELETE FROM skus", "Error: "),
    ],
)
def test_invalid_query(db_path: str, option: str, value: str, error: str):
    args = ["db", "products", "--db-path", db_path, option, value]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 1, result.output
    assert error in result.output
    assert storage.DatabaseReader(db_path).count("skus") == 1


@pytest.mark.parametrize(
    "command",
    ["products", "skus", "samples", "categories", "product-categories"],
)
def test_help_example(db_path: str, command: str):
    """The example in the help of each command works."""
    args = ["db", command, "--help"]
    output = CliRunner().invoke(cli, args).output
    example = output.split(f"ct db {command} ", 1)[1].split("\n")[0]

    result = CliRunner().invoke(
        cli, ["db", command, "--db-path", db_path, *shlex.split(example)]
    )

    assert result.exit_code == 0, result.output


def test_serve_without_frontend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, db_path: str
):
    monkeypatch.setattr(frontend, "DIST_DIR", tmp_path / "missing")

    result = CliRunner().invoke(cli, ["serve", "--db-path", db_path])

    assert result.exit_code == 1
    assert "The web frontend is not built" in result.output
    assert "npm run build" in result.output
