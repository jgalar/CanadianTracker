import datetime
import decimal
import fcntl
import json
import pathlib
import signal
from collections.abc import Callable, Iterator

import alembic.command
import alembic.config
import pytest
import sqlalchemy
import sqlalchemy.event
from typer.testing import CliRunner

from canadiantracker import fetch, storage, triangle
from canadiantracker.cli import cli


def _create_database(directory: pathlib.Path) -> str:
    path = str(directory / "inventory.db")
    storage.create_database(path)
    return path


def _fake_inventory(
    monkeypatch: pytest.MonkeyPatch,
    products: Callable[[], Iterator[triangle.Product]],
):
    """Replace the inventory with one listing `products`, without categories."""

    class Inventory:
        def __init__(self, *args: object, **kwargs: object):
            pass

        def iter_categories(self) -> Iterator[storage.CategoryInfo]:
            return iter(())

        def __iter__(self) -> Iterator[triangle.Product]:
            return products()

    monkeypatch.setattr(triangle, "ProductInventory", Inventory)


@pytest.mark.parametrize("interrupt", [False, True])
def test_failed_products_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, interrupt: bool
):
    def inventory() -> Iterator[triangle.Product]:
        bad = triangle.Product("123X", "Bad", False, "/bad")
        yield bad
        yield triangle.Product("1234567P", "Good", False, "/good")
        # The same product, listed in another category.
        yield bad
        if interrupt:
            raise KeyboardInterrupt

    _fake_inventory(monkeypatch, inventory)
    db_path = _create_database(tmp_path)
    result = CliRunner().invoke(
        cli, ["scrape", "products", "--no-skus", "--db-path", db_path]
    )

    assert result.exit_code == (130 if interrupt else 0)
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

    def inventory() -> Iterator[triangle.Product]:
        yield product(name)
        # The same product, listed in another category.
        yield product(name)
        if interrupt:
            raise KeyboardInterrupt

    _fake_inventory(monkeypatch, inventory)
    db_path = _create_database(tmp_path)
    args = ["scrape", "products", "--no-skus", "--db-path", db_path]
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


def test_products_categories(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    def category(id: str, *subcategories: object) -> dict[str, object]:
        return {"id": id, "name": id, "subcategories": list(subcategories)}

    tree = {"categories": [category("A", category("B"))]}
    listing = {
        "pagination": {"total": 1},
        "products": [
            {
                "type": "PRODUCT",
                "code": "1234567P",
                "title": "Hello",
                "badges": [],
                "url": "/foo",
            }
        ],
    }
    monkeypatch.setattr(
        triangle,
        "request_categories",
        lambda f: fetch.Response(200, json.dumps(tree)),
    )
    monkeypatch.setattr(
        triangle,
        "request_category_products",
        lambda f, category_id, page_number: fetch.Response(200, json.dumps(listing)),
    )
    db_path = _create_database(tmp_path)
    args = ["scrape", "products", "--no-skus", "--db-path", db_path]

    output = CliRunner().invoke(cli, args).output
    assert "Distinct links observed: 2\n    new: 2\n" in output
    assert "Product categories: 2 (+2)\n" in output

    output = CliRunner().invoke(cli, args).output
    assert "Distinct links observed: 2\n    new: 0\n" in output

    repository = storage.ProductRepository(db_path)
    product = repository.get_product_by_code("1234567P")
    assert product
    assert sorted(link.category.id for link in product.category_links) == ["A", "B"]


def test_products_interrupt_while_writing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    def inventory() -> Iterator[triangle.Product]:
        yield triangle.Product("1234567P", "First", False, "/first")
        yield triangle.Product("7654321P", "Second", False, "/second")

    def interrupt(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        *_: object,
    ):
        if statement.startswith("INSERT INTO products_static") and "Second" in str(
            parameters
        ):
            signal.raise_signal(signal.SIGINT)

    _fake_inventory(monkeypatch, inventory)
    db_path = _create_database(tmp_path)
    sqlalchemy.event.listen(sqlalchemy.Engine, "before_cursor_execute", interrupt)
    try:
        result = CliRunner().invoke(
            cli, ["scrape", "products", "--no-skus", "--db-path", db_path]
        )
    finally:
        sqlalchemy.event.remove(sqlalchemy.Engine, "before_cursor_execute", interrupt)

    assert result.exit_code == 130
    repository = storage.ProductRepository(db_path)
    assert sorted(p.code for p in repository.products()) == ["1234567P", "7654321P"]


@pytest.mark.parametrize(
    "command",
    [
        ["scrape", "products"],
        ["scrape", "skus"],
        ["scrape", "prices"],
        ["prune-samples"],
        ["price-history", "1234567"],
        ["upgrade"],
        ["serve"],
    ],
)
def test_missing_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, command: list[str]
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CT_DB_PATH", raising=False)

    result = CliRunner().invoke(cli, command)

    assert result.exit_code == 1
    assert "No database at" in result.output
    assert not list(tmp_path.iterdir())


def test_init(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CT_DB_PATH", raising=False)

    assert CliRunner().invoke(cli, ["init"]).exit_code == 0
    assert storage.ProductRepository("inventory.sqlite").counts().products == 0

    result = CliRunner().invoke(cli, ["init"])
    assert result.exit_code == 1
    assert "already exists" in result.output

    result = CliRunner().invoke(cli, ["init"], env={"CT_DB_PATH": "other.sqlite"})
    assert result.exit_code == 0
    assert (tmp_path / "other.sqlite").is_file()


def test_upgrade(tmp_path: pathlib.Path):
    path = str(tmp_path / "inventory.db")
    config = alembic.config.Config()
    config.set_main_option("script_location", "canadiantracker:migrations")
    engine = sqlalchemy.create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        alembic.command.upgrade(config, "c3a9d5e17f42")
    engine.dispose()
    args = ["--db-path", path]

    result = CliRunner().invoke(cli, ["db", "tables", *args])
    assert result.exit_code == 1
    assert "ct upgrade" in result.output

    result = CliRunner().invoke(cli, ["upgrade", *args])
    assert result.exit_code == 0, result.output
    assert "Upgraded database" in result.output

    result = CliRunner().invoke(cli, ["upgrade", *args])
    assert "already up to date" in result.output
    assert CliRunner().invoke(cli, ["db", "tables", *args]).exit_code == 0


def _database_with_products(directory: pathlib.Path, num_products: int) -> str:
    path = _create_database(directory)
    repository = storage.ProductRepository(path)
    for i in range(1, num_products + 1):
        repository.add_product(f"{i:07}P", f"Product {i}", False, "/p")
    repository.commit()
    return path


def _fake_product_family(
    monkeypatch: pytest.MonkeyPatch,
    respond: Callable[[str], fetch.Response],
):
    monkeypatch.setattr(
        triangle,
        "request_product_family",
        lambda f, product_code: respond(product_code),
    )
    monkeypatch.setattr(triangle.time, "sleep", lambda delay: None)


def _skus_response(*codes: str) -> fetch.Response:
    skus = [{"code": code, "formattedCode": code} for code in codes]
    return fetch.Response(200, json.dumps({"skus": skus}))


def test_skus_summary(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    flaky_tries = 0

    def respond(code: str) -> fetch.Response:
        nonlocal flaky_tries
        if code == "0000001P":
            return _skus_response("0000001", "0000002")
        if code == "0000002P":
            return _skus_response()
        if code == "0000003P":
            return fetch.Response(410, "")
        if code == "0000004P":
            raise fetch.FetchError("timed out")
        flaky_tries += 1
        if flaky_tries == 1:
            raise fetch.FetchError("reset")
        return _skus_response("0000005")

    _fake_product_family(monkeypatch, respond)
    db_path = _database_with_products(tmp_path, 5)

    result = CliRunner().invoke(cli, ["scrape", "skus", "--db-path", db_path])

    assert result.exit_code == 0, result.output
    assert "1 product(s) no longer existing:\n  0000003P Product 3\n" in result.output
    assert "  0000004P Product 4: timed out\n" in result.output
    for line in (
        "Sent: 10",
        "  without response: 6",
        "  with an error status: 0",
        "Processed: 5 of 5",
        "  with SKUs: 2",
        "  without SKUs: 1",
        "  no longer existing: 1",
        "  failed: 1",
        "Distinct SKUs recorded: 3",
        "  new: 3",
        "SKUs: 3 (+3)",
    ):
        assert f"  {line}\n" in result.output

    repository = storage.ProductRepository(db_path)
    failed = [p.code for p in repository.products() if p.skus_check_failed]
    assert failed == ["0000004P"]


@pytest.mark.parametrize("interrupt", [False, True])
def test_skus_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, interrupt: bool
):
    requested: list[str] = []

    def respond(code: str) -> fetch.Response:
        requested.append(code)
        if code == "0000001P":
            return _skus_response("0000001")
        if interrupt:
            raise KeyboardInterrupt
        return fetch.Response(403, "Denied")

    _fake_product_family(monkeypatch, respond)
    db_path = _database_with_products(tmp_path, 9)

    result = CliRunner().invoke(cli, ["scrape", "skus", "--db-path", db_path])

    outcome = "interrupted" if interrupt else "stopped"
    assert result.exit_code == (130 if interrupt else 1)
    assert f"Summary: scrape {outcome}" in result.output
    # Ten refusals: all the tries of two products.
    assert len(requested) == (2 if interrupt else 11)
    if not interrupt:
        assert "10 requests in a row were refused" in result.output

    repository = storage.ProductRepository(db_path)
    assert [sku.code for sku in repository.skus] == ["0000001"]


def test_skus_without_formatted_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    formatted_code: str | None = None

    def respond(code: str) -> fetch.Response:
        sku = {"code": "1234567", "formattedCode": formatted_code}
        return fetch.Response(200, json.dumps({"skus": [sku]}))

    _fake_product_family(monkeypatch, respond)
    db_path = _database_with_products(tmp_path, 1)
    args = ["scrape", "skus", "--db-path", db_path, "0000001P"]

    assert CliRunner().invoke(cli, args).exit_code == 0
    repository = storage.ProductRepository(db_path)
    assert [(s.code, s.formatted_code) for s in repository.skus] == [("1234567", None)]
    del repository

    result = CliRunner().invoke(cli, ["price-history", "1234567", "--db-path", db_path])
    assert result.output == "[]\n"

    # Filled in once given.
    formatted_code = "123-4567-0"
    assert CliRunner().invoke(cli, args).exit_code == 0
    repository = storage.ProductRepository(db_path)
    assert [s.formatted_code for s in repository.skus] == ["123-4567-0"]


@pytest.mark.parametrize("all_bad", [False, True])
def test_skus_unexpected_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, all_bad: bool
):
    def respond(code: str) -> fetch.Response:
        if code == "0000001P":
            # The first SKU is fine, but not the second.
            skus = [{"code": "0000001"}, {}]
            return fetch.Response(200, json.dumps({"skus": skus}))
        if all_bad:
            return fetch.Response(200, "not JSON")
        return _skus_response("0000002")

    _fake_product_family(monkeypatch, respond)
    db_path = _database_with_products(tmp_path, 12 if all_bad else 2)

    result = CliRunner().invoke(cli, ["scrape", "skus", "--db-path", db_path])

    assert "0000001P Product 1: unexpected response format" in result.output
    repository = storage.ProductRepository(db_path)
    if all_bad:
        assert result.exit_code == 1
        assert "Processed: 9 of 12" in result.output
        assert "10 products in a row" in result.output
        assert list(repository.skus) == []
    else:
        assert result.exit_code == 0
        assert "  failed: 1\n" in result.output
        assert [s.code for s in repository.skus] == ["0000002"]


@pytest.mark.parametrize("interval, num_committed", [(0, 1), (3600, 0)])
def test_periodic_commit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    interval: float,
    num_committed: int,
):
    db_path = _database_with_products(tmp_path, 2)
    monkeypatch.setattr(storage.ProductRepository, "COMMIT_INTERVAL", interval)
    committed: list[int] = []

    def respond(code: str) -> fetch.Response:
        if code == "0000002P":
            # What another process sees while the scrape is running.
            data = storage.DatabaseReader(db_path).read("skus")
            committed.append(data.total)

        return _skus_response(code[:-1])

    _fake_product_family(monkeypatch, respond)

    result = CliRunner().invoke(cli, ["scrape", "skus", "--db-path", db_path])

    assert result.exit_code == 0, result.output
    assert committed == [num_committed]
    assert storage.DatabaseReader(db_path).count("skus") == 2


def test_skus_recently_checked(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    requested: list[str] = []

    def respond(code: str) -> fetch.Response:
        requested.append(code)
        if code == "0000001P":
            return _skus_response("0000001")
        if code == "0000002P":
            return _skus_response()
        if code == "0000003P":
            return fetch.Response(404, "")
        raise fetch.FetchError("timed out")

    _fake_product_family(monkeypatch, respond)
    db_path = _database_with_products(tmp_path, 4)
    args = ["scrape", "skus", "--db-path", db_path]

    assert CliRunner().invoke(cli, args).exit_code == 0

    # Only the failed product is tried again.
    requested.clear()
    result = CliRunner().invoke(cli, args)
    assert set(requested) == {"0000004P"}
    assert "Skipped as recently checked: 3\n" in result.output

    for extra, codes in (
        (["--older-than", "0"], {"0000001P", "0000002P", "0000003P", "0000004P"}),
        (["0000001P"], {"0000001P"}),
    ):
        requested.clear()
        assert CliRunner().invoke(cli, [*args, *extra]).exit_code == 0
        assert set(requested) == codes


@pytest.mark.parametrize("age, older_than, due", [(0, 1, 0), (1, 1, 1), (1, 2, 0)])
def test_sku_check_age(tmp_path: pathlib.Path, age: int, older_than: int, due: int):
    repository = storage.ProductRepository(_database_with_products(tmp_path, 1))
    product = repository.products().one()
    repository.mark_skus_checked(product)
    assert product.skus_checked
    product.skus_checked -= datetime.timedelta(days=age)

    assert repository.products_needing_sku_scrape(older_than).count() == due


def test_prices_recently_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    db_path = _database_with_products(tmp_path, 1)
    repository = storage.ProductRepository(db_path)
    product = repository.products().one()
    codes = ["0000001", "0000002", "0000003", "0000004"]
    for code in codes:
        repository.add_sku(product, code, None)
    repository.commit()
    del repository

    requested: list[list[str]] = []

    def respond(fetcher: object, sku_codes: list[str]) -> fetch.Response:
        requested.append(list(sku_codes))
        # A retired SKU makes the whole request fail.
        if "0000003" in sku_codes:
            return fetch.Response(400, "Bad request")
        # Only one gets a price.
        skus = [
            {"code": c, "currentPrice": {"value": 1}, "priceValidUntil": None}
            for c in sku_codes
            if c == "0000001"
        ]
        return fetch.Response(200, json.dumps({"skus": skus}))

    monkeypatch.setattr(triangle, "request_price_availability", respond)
    monkeypatch.setattr(triangle.time, "sleep", lambda delay: None)
    args = ["scrape", "prices", "--db-path", db_path]

    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert "0000001 $1.00" in result.output

    requested.clear()
    result = CliRunner().invoke(cli, args)
    assert requested == []
    assert "Skipped as recently checked: 4\n" in result.output

    assert CliRunner().invoke(cli, [*args, "--older-than", "0"]).exit_code == 0
    assert requested[0] == codes


def test_prices_failed_request(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    db_path = _database_with_products(tmp_path, 1)
    repository = storage.ProductRepository(db_path)
    repository.add_sku(repository.products().one(), "0000001", None)
    repository.commit()
    del repository

    monkeypatch.setattr(
        triangle,
        "request_price_availability",
        lambda f, sku_codes: fetch.Response(500, "Error"),
    )
    monkeypatch.setattr(triangle.time, "sleep", lambda delay: None)

    result = CliRunner().invoke(cli, ["scrape", "prices", "--db-path", db_path])

    assert result.exit_code == 0, result.output
    repository = storage.ProductRepository(db_path)
    assert repository.skus_needing_price_scrape(1).count() == 1
    assert repository.skus.one().price_check_failed


@pytest.mark.parametrize(
    "incomplete, dev_limit", [(False, False), (True, False), (False, True)]
)
def test_products_recently_listed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    incomplete: bool,
    dev_limit: bool,
):
    tree = {
        "categories": [{"id": id, "name": id, "subcategories": []} for id in ("A", "B")]
    }
    requested: list[str] = []

    def respond(fetcher: object, category_id: str, page_number: int) -> fetch.Response:
        requested.append(category_id)
        # B has two pages, the first one lacking products if not full.
        num_pages = 2 if category_id == "B" else 1
        size = 1 if category_id == "A" or incomplete or page_number == 2 else 48
        products = [
            {
                "type": "PRODUCT",
                "code": f"{page_number}{i:06}P",
                "title": "Hello",
                "badges": [],
                "url": "/foo",
            }
            for i in range(size)
        ]
        listing = {"pagination": {"total": num_pages}, "products": products}
        return fetch.Response(200, json.dumps(listing))

    monkeypatch.setattr(
        triangle,
        "request_categories",
        lambda f: fetch.Response(200, json.dumps(tree)),
    )
    monkeypatch.setattr(triangle, "request_category_products", respond)
    monkeypatch.setattr(triangle.time, "sleep", lambda delay: None)
    db_path = _create_database(tmp_path)
    args = ["scrape", "products", "--no-skus", "--db-path", db_path]
    limit = ["--dev-max-pages-per-category", "1"] if dev_limit else []

    result = CliRunner().invoke(cli, [*args, *limit])
    assert result.exit_code == 0, result.output

    requested.clear()
    result = CliRunner().invoke(cli, [*args, "--older-than", "1"])
    assert result.exit_code == 0, result.output
    complete = not incomplete and not dev_limit
    repository = storage.ProductRepository(db_path)
    failed = {c.id for c in repository.categories if c.listing_failed}
    # Leaving pages out is not a failure.
    assert failed == ({"B"} if incomplete and not dev_limit else set())
    del repository
    assert set(requested) == (set() if complete else {"B"})
    skipped = 2 if complete else 1
    assert f"Categories skipped as recently listed: {skipped}\n" in result.output

    # Nothing is skipped by default.
    requested.clear()
    assert CliRunner().invoke(cli, args).exit_code == 0
    assert set(requested) == {"A", "B"}


@pytest.mark.parametrize(
    "selection, expected",
    [
        (["0000001"], {"0000001"}),
        (["0000002P"], {"0000002", "0000003"}),
        (["0000001", "0000002", "0000002P"], None),
        # Nothing selected, rather than everything.
        (["0000003P"], set()),
    ],
)
def test_prices_selection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    selection: list[str],
    expected: set[str] | None,
):
    db_path = _database_with_products(tmp_path, 3)
    repository = storage.ProductRepository(db_path)
    for sku, product in (("1", 1), ("2", 2), ("3", 2)):
        entry = repository.get_product_by_code(f"{product:07}P")
        assert entry
        repository.add_sku(entry, f"000000{sku}", None)
    # Selected SKUs are processed even if recently checked.
    repository.mark_prices_checked(["0000001", "0000002", "0000003"])
    repository.commit()
    del repository
    requested: list[str] = []

    def respond(fetcher: object, sku_codes: list[str]) -> fetch.Response:
        requested.extend(sku_codes)
        return fetch.Response(200, json.dumps({"skus": []}))

    monkeypatch.setattr(triangle, "request_price_availability", respond)
    args = ["scrape", "prices", "--db-path", db_path, *selection]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output
    if expected is None:
        expected = {"0000001", "0000002", "0000003"}
    assert sorted(requested) == sorted(expected)
    assert ("No known SKU for product 0000003P" in result.output) == (
        "0000003P" in selection
    )


@pytest.mark.parametrize(
    "command, selection, message",
    [
        ("prices", ["0000001", "9999999"], "No SKU in the database"),
        ("prices", ["9999999P"], "No product in the database"),
        ("prices", ["badP"], "Wrong format"),
        ("prices", ["bad"], "No SKU in the database"),
        ("skus", ["9999999P"], "No product in the database"),
        ("skus", ["0000001P", "bad"], "Wrong format"),
    ],
)
def test_unknown_selection(
    tmp_path: pathlib.Path, command: str, selection: list[str], message: str
):
    db_path = _database_with_products(tmp_path, 1)
    repository = storage.ProductRepository(db_path)
    repository.add_sku(repository.products().one(), "0000001", None)
    repository.commit()
    del repository

    result = CliRunner().invoke(
        cli, ["scrape", command, "--db-path", db_path, *selection]
    )

    assert result.exit_code == 1
    assert message in result.output


def test_prices_on_sale_and_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    db_path = _database_with_products(tmp_path, 1)
    repository = storage.ProductRepository(db_path)
    product = repository.products().one()
    # Two batches: the second one only has a SKU unknown to the retailer.
    codes = [f"{i:07}" for i in range(1, 52)]
    for code in codes:
        repository.add_sku(product, code, None)
    repository.commit()
    del repository
    requests = 0

    def respond(fetcher: object, sku_codes: list[str]) -> fetch.Response:
        nonlocal requests
        requests += 1
        if sku_codes == codes[50:]:
            error = "Atleast one of SKU/Product must be included."
            return fetch.Response(404, json.dumps({"errors": [error]}))
        skus = [
            {
                "code": code,
                "currentPrice": {"value": 1},
                "isOnSale": on_sale,
                "priceValidUntil": None,
            }
            for code, on_sale in (("0000001", True), ("0000002", False))
        ]
        return fetch.Response(200, json.dumps({"skus": skus}))

    monkeypatch.setattr(triangle, "request_price_availability", respond)
    monkeypatch.setattr(triangle.PriceFetcher, "_BATCH_SIZE", 50)

    result = CliRunner().invoke(cli, ["scrape", "prices", "--db-path", db_path])

    assert result.exit_code == 0, result.output
    assert requests == 2
    repository = storage.ProductRepository(db_path)
    samples = {sample.sku.code: sample.in_promo for sample in repository.samples}
    assert samples == {"0000001": True, "0000002": False}
    # All of them got an answer.
    assert repository.skus_needing_price_scrape(1).count() == 0


def _database_with_skus(directory: pathlib.Path, num_skus: int) -> str:
    path = _database_with_products(directory, 1)
    repository = storage.ProductRepository(path)
    product = repository.products().one()
    for i in range(1, num_skus + 1):
        repository.add_sku(product, f"{i:07}", None)
    repository.commit()
    return path


def _fake_prices(
    monkeypatch: pytest.MonkeyPatch,
    respond: Callable[[list[str]], fetch.Response],
):
    monkeypatch.setattr(
        triangle, "request_price_availability", lambda f, codes: respond(codes)
    )
    monkeypatch.setattr(triangle.time, "sleep", lambda delay: None)
    # Small batches, for fewer SKUs in the tests.
    monkeypatch.setattr(triangle.PriceFetcher, "_BATCH_SIZE", 50)


def _prices_response(*skus: dict[str, object]) -> fetch.Response:
    return fetch.Response(200, json.dumps({"skus": skus}))


def _price(code: str, value: int = 1) -> dict[str, object]:
    return {"code": code, "currentPrice": {"value": value}, "isOnSale": False}


@pytest.mark.parametrize("discard_equal, num_samples", [(False, 3), (True, 2)])
def test_prices_keep_equal_samples_by_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    discard_equal: bool,
    num_samples: int,
):
    db_path = _database_with_products(tmp_path, 1)
    repository = storage.ProductRepository(db_path)
    repository.add_sku(repository.products().one(), "0000001", None)
    repository.commit()
    del repository
    _fake_prices(monkeypatch, lambda codes: _prices_response(_price("0000001")))

    args = ["scrape", "prices", "--db-path", db_path, "--older-than", "0"]
    if discard_equal:
        args.append("--discard-equal")

    for _ in range(3):
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == 0, result.output

    assert storage.DatabaseReader(db_path).count("samples") == num_samples


def test_prices_summary(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    price = 10

    def respond(codes: list[str]) -> fetch.Response:
        # The second batch always fails.
        if "0000051" in codes:
            raise fetch.FetchError("timed out")

        return _prices_response(
            _price("0000001", price),
            {"code": "0000002", "currentPrice": None},
            # Lacks the price.
            {"code": "0000003"},
        )

    _fake_prices(monkeypatch, respond)
    db_path = _database_with_skus(tmp_path, 52)
    args = ["scrape", "prices", "--db-path", db_path]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output
    assert "Failed to get the price of 3 SKU(s):\n" in result.output
    assert "  timed out: 0000051, 0000052\n" in result.output
    assert "key `currentPrice`): 0000003\n" in result.output
    for line in (
        "Sent: 6",
        "  without response: 5",
        "Processed: 52 of 52",
        "  without price: 48",
        "  failed: 3",
        "SKUs priced: 1",
        "  first price: 1",
        "Price samples: 1 (+1)",
    ):
        assert f"  {line}\n" in result.output

    # Only the failed ones are tried again.
    price = 8
    result = CliRunner().invoke(cli, args)
    assert "Skipped as recently checked: 49\n" in result.output

    result = CliRunner().invoke(cli, [*args, "--older-than", "0"])
    assert "    decreased: 1\n" in result.output


@pytest.mark.parametrize(
    "response, message, num_requests",
    [
        (fetch.Response(403, "Denied"), "10 requests in a row were refused", 10),
        (fetch.Response(200, "not JSON"), "10 responses in a row had", 10),
        (_prices_response({"code": "x"}), "10 responses in a row had", 10),
    ],
)
def test_prices_stopped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    response: fetch.Response,
    message: str,
    num_requests: int,
):
    requests = 0

    def respond(codes: list[str]) -> fetch.Response:
        nonlocal requests
        requests += 1
        return response

    _fake_prices(monkeypatch, respond)
    db_path = _database_with_skus(tmp_path, 600)

    result = CliRunner().invoke(cli, ["scrape", "prices", "--db-path", db_path])

    assert result.exit_code == 1
    assert "Summary: scrape stopped" in result.output
    assert message in result.output
    assert requests == num_requests


def test_prices_single_failure_in_refused_batch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    def respond(codes: list[str]) -> fetch.Response:
        if len(codes) > 1:
            return fetch.Response(400, "Bad request")
        if codes == ["0000002"]:
            return fetch.Response(500, "Error")
        return _prices_response(_price(codes[0]))

    _fake_prices(monkeypatch, respond)
    db_path = _database_with_skus(tmp_path, 3)

    result = CliRunner().invoke(cli, ["scrape", "prices", "--db-path", db_path])

    assert result.exit_code == 0, result.output
    assert "  got status code 500: 0000002\n" in result.output
    repository = storage.ProductRepository(db_path)
    assert sorted(s.sku.code for s in repository.samples) == ["0000001", "0000003"]


@pytest.mark.parametrize(
    "command, limit",
    [
        ("products", ["--max-requests", "2"]),
        ("skus", ["--max-requests", "2"]),
        ("prices", ["--max-requests", "1"]),
        ("skus", ["--max-duration", "0.001"]),
    ],
)
def test_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    command: str,
    limit: list[str],
):
    """A scrape reaching its limit ends successfully with a summary."""

    def send(*args: object, **kwargs: object) -> fetch.Response:
        listing = {"pagination": {"total": 1}, "products": [], "skus": []}
        categories = [{"id": id, "name": id, "subcategories": []} for id in "ABC"]
        return fetch.Response(200, json.dumps({**listing, "categories": categories}))

    monkeypatch.setattr(fetch.CurlFetcher, "get", send)
    monkeypatch.setattr(fetch.CurlFetcher, "post", send)
    monkeypatch.setattr(triangle.time, "sleep", lambda delay: None)
    db_path = _database_with_products(tmp_path, 120)
    repository = storage.ProductRepository(db_path)
    for index in range(1, 121):
        product = repository.get_product_by_code(f"{index:07}P")
        assert product
        repository.add_sku(product, f"{index:07}", None)
    repository.commit()
    del repository
    args = ["--request-interval", "1", "scrape", command, "--db-path", db_path]

    result = CliRunner().invoke(cli, [*args, *limit])

    assert result.exit_code == 0, result.output
    assert "Summary: scrape stopped at its limit" in result.output
    assert "Reached the" in result.output


@pytest.mark.parametrize("command", ["products", "skus", "prices"])
def test_lock(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, command: str):
    _fake_inventory(monkeypatch, lambda: iter(()))
    db_path = _create_database(tmp_path)
    # The same database, reached through another path.
    link = tmp_path / "link.db"
    link.symlink_to(db_path)
    args = ["scrape", command, "--db-path", str(link)]

    with open(db_path + ".lock", "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        result = CliRunner().invoke(cli, args)

    assert result.exit_code == 1
    assert "Another scrape" in result.output

    # The lock is released at the end of each command.
    for _ in range(2):
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == 0, result.output


def test_no_lock_without_database(tmp_path: pathlib.Path):
    args = ["scrape", "prices", "--db-path", str(tmp_path / "missing.db")]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1
    assert not list(tmp_path.iterdir())


def test_products_resume(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    """A category larger than the limit gets listed over several runs."""
    requested: list[int] = []

    def respond(fetcher: object, category_id: str, page_number: int) -> fetch.Response:
        # The limit applies to what the fetcher sends.
        assert isinstance(fetcher, fetch.Fetcher)
        fetcher.get("", headers={})
        requested.append(page_number)
        products = [
            {
                "type": "PRODUCT",
                "code": f"{page_number}{i:06}P",
                "title": "Hello",
                "badges": [],
                "url": "/foo",
            }
            for i in range(48)
        ]
        listing = {"pagination": {"total": 5}, "products": products}
        return fetch.Response(200, json.dumps(listing))

    tree = {"categories": [{"id": "A", "name": "A", "subcategories": []}]}
    monkeypatch.setattr(
        fetch.CurlFetcher, "get", lambda *args, **kwargs: fetch.Response(200, "")
    )
    monkeypatch.setattr(
        triangle,
        "request_categories",
        lambda f: fetch.Response(200, json.dumps(tree)),
    )
    monkeypatch.setattr(triangle, "request_category_products", respond)
    db_path = _create_database(tmp_path)
    args = [
        "--request-interval",
        "0",
        "scrape",
        "products",
        "--no-skus",
        "--db-path",
        db_path,
    ]

    for expected in ([1, 2], [3, 4], [5]):
        requested.clear()
        result = CliRunner().invoke(cli, [*args, "--max-requests", "2"])
        assert result.exit_code == 0, result.output
        assert requested == expected

    repository = storage.ProductRepository(db_path)
    assert repository.recently_listed_category_ids(1) == {"A"}
    assert repository.category_resume_points() == {}
    assert repository.counts().products == 5 * 48


def test_resume_point_expiry(tmp_path: pathlib.Path):
    repository = storage.ProductRepository(_create_database(tmp_path))
    category = triangle._ProductCategory("A", "A", [])
    repository.sync_categories([category])
    point = triangle.ResumePoint(3, True)
    repository.set_category_resume_point("A", point)
    assert repository.category_resume_points() == {"A": point}

    entry = repository.categories.one()
    assert entry.resume_time
    entry.resume_time -= repository.RESUME_MAX_AGE
    assert repository.category_resume_points() == {}


def _listed_products() -> Iterator[triangle.Product]:
    """Products as listed: single-SKU with its SKU, multi-SKU, unknown, missing,
    failing, and the multi-SKU one again."""
    single = triangle.Product(
        "0000001P",
        "Single",
        False,
        "/s",
        False,
        triangle.Sku("0000001", "000-0001-0"),
        decimal.Decimal(5),
    )
    multi = triangle.Product("0000002P", "Multi", False, "/m", True)
    yield single
    yield multi
    yield triangle.Product("0000003P", "Unknown", False, "/u")
    yield triangle.Product("0000004P", "Missing", False, "/g", True)
    yield triangle.Product("0000005P", "Failing", False, "/f", True)
    # Listed in another category.
    yield multi


def test_products_fetch_skus(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    requested: list[str] = []

    def respond(code: str) -> fetch.Response:
        requested.append(code)
        if code == "0000004P":
            return fetch.Response(410, "")
        if code == "0000005P":
            raise fetch.FetchError("timed out")
        if code == "0000003P":
            return _skus_response()
        return _skus_response("0000002", "0000012")

    _fake_inventory(monkeypatch, _listed_products)
    _fake_product_family(monkeypatch, respond)
    db_path = _create_database(tmp_path)
    args = ["--request-interval", "0", "scrape", "products", "--db-path", db_path]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output
    assert requested == ["0000002P", "0000003P", "0000004P"] + ["0000005P"] * 5
    assert "1 product(s) no longer existing:\n  0000004P Missing\n" in result.output
    assert "Failed to get the SKUs of 1 product(s):\n" in result.output
    for line in (
        "Checked: 4",
        "with SKUs: 1",
        "without SKUs: 1",
        "no longer existing: 1",
        "failed: 1",
        "Distinct SKUs recorded: 2",
    ):
        assert f"  {line}\n" in result.output

    repository = storage.ProductRepository(db_path)
    skus = {s.code: s.product.code for s in repository.skus}
    assert skus == {
        "0000001": "0000001P",
        "0000002": "0000002P",
        "0000012": "0000002P",
    }
    checked = {p.code for p in repository.products() if p.skus_checked}
    assert checked == {"0000002P", "0000003P", "0000004P"}
    failed = {p.code for p in repository.products() if p.skus_check_failed}
    assert failed == {"0000005P"}
    del repository

    # Only the failed product is tried again, then all of them on request.
    requested.clear()
    assert CliRunner().invoke(cli, args).exit_code == 0
    assert set(requested) == {"0000005P"}
    requested.clear()
    assert CliRunner().invoke(cli, [*args, "--skus-older-than", "0"]).exit_code == 0
    assert set(requested) == {"0000002P", "0000003P", "0000004P", "0000005P"}


def test_products_no_skus(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    _fake_inventory(monkeypatch, _listed_products)
    _fake_product_family(monkeypatch, lambda code: pytest.fail("Requested"))
    db_path = _create_database(tmp_path)
    args = ["scrape", "products", "--no-skus", "--db-path", db_path]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output
    assert "Products whose SKUs were fetched" not in result.output


def test_products_skus_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    """The limit covers the requests for the SKUs."""
    requested: list[str] = []

    def respond(fetcher: fetch.Fetcher, code: str) -> fetch.Response:
        fetcher.get("", headers={})
        requested.append(code)
        return _skus_response()

    _fake_inventory(monkeypatch, _listed_products)
    monkeypatch.setattr(triangle, "request_product_family", respond)
    monkeypatch.setattr(
        fetch.CurlFetcher, "get", lambda *args, **kwargs: fetch.Response(200, "")
    )
    db_path = _create_database(tmp_path)
    args = ["--request-interval", "0", "scrape", "products", "--db-path", db_path]

    result = CliRunner().invoke(cli, [*args, "--max-requests", "2"])

    assert result.exit_code == 0, result.output
    assert "Summary: scrape stopped at its limit" in result.output
    assert requested == ["0000002P", "0000003P"]


def test_products_skus_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    def products() -> Iterator[triangle.Product]:
        for index in range(1, 30):
            yield triangle.Product(f"{index:07}P", "Multi", False, "/m", True)

    _fake_inventory(monkeypatch, products)
    _fake_product_family(monkeypatch, lambda code: fetch.Response(403, "Denied"))
    db_path = _create_database(tmp_path)

    result = CliRunner().invoke(cli, ["scrape", "products", "--db-path", db_path])

    assert result.exit_code == 1
    assert "Summary: scrape stopped" in result.output
    assert "were refused" in result.output
