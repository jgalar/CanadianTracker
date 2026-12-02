import dataclasses
import datetime
import decimal
import os
import os.path
import sqlite3
from collections.abc import Callable

import alembic.command
import alembic.config
import pytest
import sqlalchemy

from canadiantracker import storage


# Create a database in a temporary directory and initialize it with the
# expected schema.  Return a repository object using that database.
@pytest.fixture
def repository(tmp_path: str) -> storage.ProductRepository:
    sqlite_db_path = os.path.join(tmp_path, "inventory.db")
    storage.create_database(sqlite_db_path)

    return storage.ProductRepository(sqlite_db_path)


def test_add_product(repository: storage.ProductRepository):
    repository.add_product("1234567P", "Hello", False, "/foo")
    products = list(repository.products())
    assert len(products) == 1
    p = products[0]
    assert p.code == "1234567P"
    assert not p.is_in_clearance
    assert p.name == "Hello"
    assert p.url == "/foo"
    assert len(list(p.skus)) == 0


def test_add_product_wrong_code_format(repository: storage.ProductRepository):
    with pytest.raises(ValueError):
        repository.add_product("1234567", "Hello", False, "/foo")


def test_list_products_filter(repository: storage.ProductRepository):
    repository.add_product("1234567P", "Hello", False, "/foo")
    repository.add_product("2345678P", "Hello", False, "/foo")
    repository.add_product("3456789P", "Hello", False, "/foo")

    products = sorted(
        repository.products(["1234567P", "3456789P"]), key=lambda p: p.code
    )
    assert len(products) == 2
    assert products[0].code == "1234567P"
    assert products[1].code == "3456789P"


def test_list_products_filter_wrong_code_format(repository: storage.ProductRepository):
    with pytest.raises(ValueError):
        repository.products(["1234567p"])


def test_get_product_by_code(repository: storage.ProductRepository):
    repository.add_product("1234567P", "Hello", False, "/foo")

    product = repository.get_product_by_code("1234567P")
    assert product
    assert product.code == "1234567P"


def test_get_product_by_code_wrong_code_format(repository: storage.ProductRepository):
    with pytest.raises(ValueError):
        repository.get_product_by_code("1234567p")


# Create a database at the given revision, or bring it to that revision.
def migrate_to(path: str, revision: str):
    engine = sqlalchemy.create_engine(f"sqlite:///{path}")
    config = alembic.config.Config()
    config.set_main_option("script_location", "canadiantracker:migrations")

    with engine.begin() as connection:
        config.attributes["connection"] = connection
        alembic.command.upgrade(config, revision)

    engine.dispose()


# Create a database at an old revision, containing one product.
def create_old_database(path: str, sku: str):
    migrate_to(path, "4e2a96338a6c")
    engine = sqlalchemy.create_engine(f"sqlite:///{path}")

    with engine.begin() as connection:
        connection.execute(
            sqlalchemy.text(
                "INSERT INTO products_static (name, code, sku) "
                "VALUES ('Hello', '1234567P', :sku)"
            ),
            {"sku": sku},
        )

    engine.dispose()


def dump_database(path: str) -> list[str]:
    connection = sqlite3.connect(path)
    dump = list(connection.iterdump())
    connection.close()
    return dump


def test_upgrade_old_database(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    create_old_database(path, "123-4567-8")

    storage.upgrade_database(path)

    repository = storage.ProductRepository(path)
    assert [s.code for s in repository.skus] == ["1234567"]


# Fail in a late migration, after earlier ones have modified the database.
def test_late_migration_failure_is_rolled_back(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    create_old_database(path, "123-4567-8")
    # The "add index to samples" migration fails if this name is taken.
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE ix_samples_sku_index (x)")
    connection.close()
    before = dump_database(path)

    with pytest.raises(storage.DatabaseUpgradeException, match="ix_samples"):
        storage.upgrade_database(path)

    assert dump_database(path) == before


def test_failed_migration_is_rolled_back(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    # This SKU format makes the "add skus table" migration raise.
    create_old_database(path, "garbage")
    with open(path, "rb") as f:
        before = f.read()

    with pytest.raises(storage.DatabaseUpgradeException):
        storage.upgrade_database(path)

    with open(path, "rb") as f:
        assert f.read() == before


def test_failed_initialization_leaves_no_file(
    tmp_path: str, monkeypatch: pytest.MonkeyPatch
):
    path = os.path.join(tmp_path, "inventory.db")
    monkeypatch.setattr(storage.ProductRepository, "ALEMBIC_REVISION", "bogus")

    with pytest.raises(storage.DatabaseCreationException):
        storage.create_database(path)

    assert not os.path.exists(path)


def test_upgrade_unrelated_database(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE unrelated (x)")
    connection.close()
    before = dump_database(path)

    with pytest.raises(storage.DatabaseUpgradeException):
        storage.upgrade_database(path)

    assert dump_database(path) == before


@pytest.mark.parametrize(
    "prices, kept",
    [
        # The start of each price interval and the latest sample are kept.
        ([1], [0]),
        ([1, 1], [0, 1]),
        ([1, 1, 1, 1], [0, 3]),
        ([1, 2, 2, 2, 1], [0, 1, 3, 4]),
    ],
)
def test_discard_equal_samples(
    repository: storage.ProductRepository, prices: list[int], kept: list[int]
):
    repository.add_product("1234567P", "Hello", False, "/foo")
    product = repository.get_product_by_code("1234567P")
    assert product
    repository.add_sku(product, "1234567", "123-4567-8")

    # The time of each sample, to identify them.
    times: list[datetime.datetime] = []
    for price in prices:
        repository.add_product_price_sample(
            "1234567", decimal.Decimal(price), False, discard_equal=True
        )
        repository.flush()
        times.append(max(s.sample_time for s in repository.samples))

    samples = sorted(repository.samples, key=lambda s: s.sample_time)
    assert [s.sample_time for s in samples] == [times[i] for i in kept]


def test_multi_sku_flag(repository: storage.ProductRepository):
    def add(is_multi_sku: bool | None) -> bool | None:
        return repository.add_product(
            "1234567P", "Hello", False, "/foo", is_multi_sku
        ).product.is_multi_sku

    assert add(None) is None
    assert add(False) is False
    # None means unknown, it doesn't erase what we know.
    assert add(None) is False
    assert add(True) is True


def test_products_needing_sku_scrape(repository: storage.ProductRepository):
    cases = [
        # code, is_multi_sku, has a SKU
        ("0000001P", False, True),
        ("0000002P", False, False),
        ("0000003P", True, True),
        ("0000004P", True, False),
        ("0000005P", None, True),
        ("0000006P", None, False),
    ]
    for code, is_multi_sku, has_sku in cases:
        product = repository.add_product(
            code, "Hello", False, "/foo", is_multi_sku
        ).product
        if has_sku:
            repository.add_sku(product, code[:7], f"000-000{code[6]}-0")

    codes = sorted(p.code for p in repository.products_needing_sku_scrape())
    assert codes == [code for code, _, _ in cases[1:]]


@pytest.mark.parametrize(
    "older_than, expected",
    [
        (0, ["0000001", "0000002", "0000003", "0000004"]),
        (1, ["0000002", "0000003", "0000004"]),
        (2, ["0000003", "0000004"]),
        (10, ["0000004"]),
    ],
)
def test_skus_needing_price_scrape(
    repository: storage.ProductRepository, older_than: int, expected: list[str]
):
    product = repository.add_product("1234567P", "Hello", False, "/foo").product
    today = datetime.datetime.combine(datetime.date.today(), datetime.time.min)
    # Age of the sample of each SKU, None for no sample.
    ages = [
        datetime.timedelta(0),
        # Less than 24 hours old, but from yesterday.
        datetime.timedelta(seconds=1),
        datetime.timedelta(days=5),
        None,
    ]
    for index, age in enumerate(ages, start=1):
        code = f"000000{index}"
        repository.add_sku(product, code, f"000-000{index}-0")
        if age is None:
            continue

        repository.add_product_price_sample(
            code, decimal.Decimal(1), False, discard_equal=False
        )
        sku = repository.get_sku_by_code(code)
        assert sku
        sku.samples[-1].sample_time = today - age

    codes = sorted(s.code for s in repository.skus_needing_price_scrape(older_than))
    assert codes == expected


def test_balloon_bouquet_product_code(repository: storage.ProductRepository):
    repository.add_product("1234567Q", "Balloons", False, "/foo")
    assert repository.get_product_by_code("1234567Q")


@dataclasses.dataclass
class _Category:
    id: str
    name: str
    parent_id: str | None = None
    url: str | None = None


def test_sync_categories(repository: storage.ProductRepository):
    result = repository.sync_categories(
        [_Category("A", "a"), _Category("B", "b", "A"), _Category("C", "c")]
    )
    assert result == storage.CategorySyncResult(num_added=3)

    # B is renamed and moved, A disappears and D appears.
    result = repository.sync_categories(
        [_Category("C", "c"), _Category("B", "new", "C"), _Category("D", "d", "B")]
    )
    assert result == storage.CategorySyncResult(
        num_added=1, num_renamed=1, num_moved=1, num_absent=1
    )

    entries = {c.id: c for c in repository.categories}
    assert entries.keys() == {"A", "B", "C", "D"}
    assert entries["B"].name == "new"
    assert entries["B"].parent is entries["C"]
    assert entries["D"].parent is entries["B"]
    assert entries["A"].last_seen < entries["B"].last_seen
    assert entries["B"].first_seen < entries["B"].last_seen


def test_add_product_category(repository: storage.ProductRepository):
    repository.sync_categories([_Category("A", "a"), _Category("B", "b", "A")])
    product = repository.add_product("1234567P", "Hello", False, "/foo").product

    assert repository.add_product_category(product, "B")
    assert not repository.add_product_category(product, "B")
    assert repository.add_product_category(product, "A")
    assert sorted(link.category.id for link in product.category_links) == ["A", "B"]
    assert repository.counts().product_categories == 2


@pytest.mark.parametrize(
    "open_database", [storage.upgrade_database, storage.ProductRepository]
)
def test_missing_database_is_not_created(
    tmp_path: str, open_database: Callable[[str], object]
):
    path = os.path.join(tmp_path, "inventory.db")

    with pytest.raises(storage.DatabaseNotFoundException):
        open_database(path)

    assert not os.path.exists(path)


def test_empty_file_is_not_upgraded(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    open(path, "w").close()

    with pytest.raises(storage.DatabaseUpgradeException, match="no alembic revision"):
        storage.upgrade_database(path)

    assert os.path.getsize(path) == 0


def test_create_database_keeps_existing_file(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    with open(path, "w") as f:
        f.write("precious")

    with pytest.raises(storage.DatabaseCreationException, match="already exists"):
        storage.create_database(path)

    with open(path) as f:
        assert f.read() == "precious"


def test_upgrade_sample_sku_index(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    create_old_database(path, "123-4567-8")
    storage.upgrade_database(path)

    repository = storage.ProductRepository(path)
    repository.add_product_price_sample("1234567", decimal.Decimal("2"), False, False)
    repository.commit()

    connection = sqlite3.connect(path)
    types = connection.execute("SELECT typeof(sku_index) FROM samples").fetchall()
    assert types == [("integer",)]
    # Looking for the samples of each SKU must not scan the whole table.
    plan = connection.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM skus WHERE NOT EXISTS "
        '(SELECT 1 FROM samples WHERE skus."index" = samples.sku_index)'
    ).fetchall()
    connection.close()
    assert any("USING" in row[-1] and "samples" in row[-1] for row in plan)


@pytest.mark.parametrize("sku_index, valid", [("1", True), ("garbage", False)])
def test_upgrade_text_sku_index(tmp_path: str, sku_index: str, valid: bool):
    path = os.path.join(tmp_path, "inventory.db")
    migrate_to(path, "e5b1c7d83a20")
    connection = sqlite3.connect(path)
    connection.execute(
        "INSERT INTO samples (sample_time, sku_index, in_promo, price_cents) "
        "VALUES ('2026-01-01 00:00:00.000000', ?, 0, 100)",
        (sku_index,),
    )
    connection.commit()
    connection.close()
    before = dump_database(path)

    if valid:
        storage.upgrade_database(path)
        data = storage.DatabaseReader(path).read("samples")
        assert dict(zip((c.name for c in data.columns), data.rows[0]))["sku_index"] == 1
    else:
        with pytest.raises(storage.DatabaseUpgradeException, match="non-integer"):
            storage.upgrade_database(path)
        assert dump_database(path) == before


def test_upgrade_samples_time_and_key(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    migrate_to(path, "b8d1f5a3e627")
    connection = sqlite3.connect(path)
    connection.executemany(
        "INSERT INTO samples (sample_time, sku_index, in_promo, price_cents) "
        "VALUES (?, ?, ?, ?)",
        [
            ("2026-01-01 12:34:56.789012", 1, 1, 100),
            ("2026-07-01 00:00:00.000000", 2, 0, 250),
        ],
    )
    connection.commit()
    connection.close()

    storage.upgrade_database(path)

    connection = sqlite3.connect(path)
    rows = connection.execute(
        "SELECT typeof(sample_time), sku_index, in_promo, price_cents FROM samples "
        "ORDER BY sku_index"
    ).fetchall()
    connection.close()
    assert rows == [("integer", 1, 1, 100), ("integer", 2, 0, 250)]

    # The local times are kept, minus the fractions of seconds.
    repository = storage.ProductRepository(path)
    assert [s.sample_time for s in repository.samples] == [
        datetime.datetime(2026, 1, 1, 12, 34, 56),
        datetime.datetime(2026, 7, 1, 0, 0, 0),
    ]


def test_upgrade_samples_without_rowid(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    migrate_to(path, "c9e2a4b7d156")
    connection = sqlite3.connect(path)
    connection.executemany(
        "INSERT INTO samples (sample_time, sku_index, in_promo, price_cents) "
        "VALUES (?, ?, ?, ?)",
        [
            (200, 2, 0, 250),
            (100, 1, 1, 100),
            # Same SKU and time: the first one is kept.
            (100, 1, 0, 999),
        ],
    )
    connection.commit()
    connection.close()

    storage.upgrade_database(path)

    connection = sqlite3.connect(path)
    rows = connection.execute("SELECT * FROM samples").fetchall()
    sql = connection.execute(
        "SELECT sql FROM sqlite_schema WHERE name = 'samples'"
    ).fetchone()[0]
    connection.close()
    assert rows == [(1, 100, 1, 100), (2, 200, 0, 250)]
    assert "WITHOUT ROWID" in sql


def test_sample_rejected_in_same_second(
    repository: storage.ProductRepository, monkeypatch: pytest.MonkeyPatch
):
    product = repository.add_product("1234567P", "Hello", False, "/foo").product
    repository.add_sku(product, "1234567", None)
    now = datetime.datetime.now().replace(microsecond=0)
    monkeypatch.setattr(storage, "_now", lambda: now)

    first = repository.add_product_price_sample(
        "1234567", decimal.Decimal(1), False, discard_equal=True
    )
    second = repository.add_product_price_sample(
        "1234567", decimal.Decimal(2), False, discard_equal=True
    )

    assert not first.rejected
    assert second.rejected
    assert second.previous_price == decimal.Decimal(1)
    assert [s.price for s in repository.samples] == [decimal.Decimal(1)]


def test_upgrade_drops_raw_payload(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    migrate_to(path, "e92b6f4c1a57")
    connection = sqlite3.connect(path)
    connection.execute(
        "INSERT INTO samples "
        "(sample_time, sku_index, in_promo, raw_payload, price_cents) "
        "VALUES ('2026-01-01 00:00:00.000000', 1, 1, '{}', 100)"
    )
    connection.commit()
    connection.close()

    storage.upgrade_database(path)

    data = storage.DatabaseReader(path).read("samples")
    values = dict(zip((c.name for c in data.columns), data.rows[0]))
    assert "raw_payload" not in values
    assert (values["sku_index"], values["price_cents"], values["in_promo"]) == (
        1,
        100,
        1,
    )


def test_upgrade_compacts_database(tmp_path: str):
    path = os.path.join(tmp_path, "inventory.db")
    migrate_to(path, "e92b6f4c1a57")
    connection = sqlite3.connect(path)
    connection.executemany(
        "INSERT INTO samples "
        "(sample_time, sku_index, in_promo, raw_payload, price_cents) "
        "VALUES ('2026-01-01 00:00:00.000000', 1, 0, ?, 100)",
        [("x" * 1000,)] * 1000,
    )
    connection.commit()
    connection.close()
    size_before = os.path.getsize(path)

    assert storage.upgrade_database(path)

    assert os.path.getsize(path) < size_before / 4


# The upgrade is done even if the database can't be compacted afterwards.
def test_upgrade_compaction_failure(
    tmp_path: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    path = os.path.join(tmp_path, "inventory.db")
    migrate_to(path, "e92b6f4c1a57")
    real_connect = sqlite3.connect

    def connect(database: str, **kwargs: object) -> sqlite3.Connection:
        # Only fail the connection made to compact.
        if kwargs.get("isolation_level", "") is None:
            raise sqlite3.OperationalError("disk is full")

        return real_connect(database)

    monkeypatch.setattr(storage.sqlite3, "connect", connect)

    assert storage.upgrade_database(path)

    assert "Failed to compact the database: disk is full" in caplog.text
    monkeypatch.undo()
    assert storage.DatabaseReader(path).count("samples") == 0


def test_products_oldest_checked_first(repository: storage.ProductRepository):
    now = datetime.datetime.now()
    # Days since the SKUs of each product were checked, None for never.
    for index, age in enumerate([1, None, 5, None, 3], start=1):
        product = repository.add_product(f"{index:07}P", "Hello", False, "/foo").product
        if age is not None:
            product.skus_checked = now - datetime.timedelta(days=age)

    codes = [p.code[6] for p in repository.products_needing_sku_scrape()]
    assert codes == ["2", "4", "3", "5", "1"]


@pytest.mark.parametrize("older_than", [0, 1])
def test_skus_oldest_price_first(
    repository: storage.ProductRepository, older_than: int
):
    now = datetime.datetime.now()
    product = repository.add_product("1234567P", "Hello", False, "/foo").product
    # Days since the price check and since the sample of each SKU.
    ages = [(2, None), (None, None), (9, 3), (4, 8), (None, 6), (7, None)]
    for index, (checked, sampled) in enumerate(ages, start=1):
        code = f"000000{index}"
        repository.add_sku(product, code, None)
        sku = repository.get_sku_by_code(code)
        assert sku
        if checked is not None:
            sku.price_checked = now - datetime.timedelta(days=checked)

        if sampled is not None:
            repository.add_product_price_sample(
                code, decimal.Decimal(1), False, discard_equal=False
            )
            sku.samples[-1].sample_time = now - datetime.timedelta(days=sampled)

    expected = ["2", "6", "5", "4", "3", "1"]
    codes = [s.code[6] for s in repository.skus_needing_price_scrape(older_than)]
    assert codes == expected
    codes = [s.code[6] for s in repository.selected_skus([], ["1234567P"])]
    assert codes == expected


def test_failed_attempts_go_last(repository: storage.ProductRepository):
    """A failed attempt moves an entry back, without making it checked."""
    for index in (1, 2):
        product = repository.add_product(f"{index:07}P", "Hello", False, "/foo").product
        repository.add_sku(product, f"{index:07}", None)

    first = repository.get_product_by_code("0000001P")
    assert first
    repository.mark_skus_check_failed(first)
    repository.mark_price_checks_failed(["0000001"])

    products = repository.products_needing_sku_scrape(1)
    assert [p.code for p in products] == ["0000002P", "0000001P"]
    skus = repository.skus_needing_price_scrape(1)
    assert [s.code for s in skus] == ["0000002", "0000001"]


def test_category_attempt_times(repository: storage.ProductRepository):
    categories = [_Category(id, id) for id in "ABC"]
    repository.sync_categories(categories)
    repository.mark_category_listed("A")
    repository.mark_category_listing_failed("A")
    repository.mark_category_listing_failed("B")

    times = repository.category_attempt_times()

    assert sorted(times) == ["A", "B"]
    entry = repository.categories.filter_by(id="A").one()
    assert times["A"] == entry.listing_failed
    assert repository.recently_listed_category_ids(1) == {"A"}
