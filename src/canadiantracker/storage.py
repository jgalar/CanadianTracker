from __future__ import annotations

import contextlib
import datetime
import decimal
import enum
import logging
import os
import pathlib
import re
import sqlite3
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import alembic.command
import alembic.config
import alembic.runtime.migration
import alembic.script
import sqlalchemy
import sqlalchemy.exc
from sqlalchemy import event, func, orm
from sqlalchemy.orm import Mapped, mapped_column, object_session, relationship

from canadiantracker import triangle

if TYPE_CHECKING:
    from sqlalchemy.pool.base import _ConnectionRecord

logger = logging.getLogger(__name__)


@dataclass
class SkuPriceStats:
    """Price statistics for a SKU (current, all-time low/high), all values in cents."""

    current: int
    all_time_low: int
    all_time_high: int


@dataclass
class DatabaseCounts:
    """Number of entries in a database."""

    products: int
    skus: int
    samples: int
    categories: int
    product_categories: int


@dataclass
class TableColumn:
    """A column of a database table."""

    name: str
    is_numeric: bool


@dataclass
class TableRows:
    """Consecutive rows of a database table."""

    columns: list[TableColumn]
    # The values, as stored, in the order of `columns`.
    rows: list[tuple[object, ...]]
    # Position of the first of these rows among those queried, starting at 0.
    first_row: int
    # Number of rows queried, shown or not.
    total: int


@dataclass
class ProductAddResult:
    """What ProductRepository.add_product did."""

    product: _StorageProduct
    is_new: bool
    # Names of the properties of an already known product that were changed.
    updated_fields: list[str]


class SkuAddResult(enum.Enum):
    """What ProductRepository.add_sku did."""

    NEW = enum.auto()
    UNCHANGED = enum.auto()
    # The SKU was associated with another product.
    MOVED = enum.auto()


@dataclass
class PriceSampleAddResult:
    """What ProductRepository.add_product_price_sample did."""

    # Price of the latest sample before the new one, if any.
    previous_price: decimal.Decimal | None
    # Whether that sample was removed, being redundant.
    discarded_previous: bool
    # Whether the new sample was not recorded: the SKU already has one made in
    # the same second.
    rejected: bool = False


class CategoryInfo(Protocol):
    """A category of the retailer's category tree, to be recorded."""

    @property
    def id(self) -> str:
        """ID given by the retailer."""
        ...

    @property
    def name(self) -> str:
        """Name of the category."""
        ...

    @property
    def url(self) -> str | None:
        """Page of the category, if known."""
        ...

    @property
    def parent_id(self) -> str | None:
        """ID of the parent, None at the top level."""
        ...


@dataclass
class CategorySyncResult:
    """What ProductRepository.sync_categories did."""

    num_added: int = 0
    num_renamed: int = 0
    num_moved: int = 0
    # Categories of the database which are not in the tree, no longer or since
    # some earlier synchronization.
    num_absent: int = 0


class _UnixTime(sqlalchemy.types.TypeDecorator[datetime.datetime]):
    """A local time, stored as a count of seconds since the Unix epoch.

    Much smaller in the database than the text that DateTime makes: there are
    many samples."""

    impl = sqlalchemy.Integer
    cache_ok = True

    def process_bind_param(
        self, value: datetime.datetime | None, dialect: sqlalchemy.Dialect
    ) -> int | None:
        return None if value is None else int(value.timestamp())

    def process_result_value(
        self, value: int | None, dialect: sqlalchemy.Dialect
    ) -> datetime.datetime | None:
        return None if value is None else datetime.datetime.fromtimestamp(value)


class _Base(orm.DeclarativeBase):
    metadata = sqlalchemy.MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class _AlembicRevision(_Base):
    __tablename__ = "alembic_version"

    version_num = sqlalchemy.Column(sqlalchemy.String, primary_key=True)


class _StorageProduct(_Base):
    """A product listed in the store's inventory."""

    __tablename__ = "products_static"

    index: Mapped[int] = mapped_column(primary_key=True, unique=True, index=True)
    name: Mapped[str]
    code: Mapped[str] = mapped_column(unique=True)
    is_in_clearance: Mapped[bool | None]
    # last time this entry was returned when listing the inventory
    # this will be used to prune stale product entries
    last_listed: Mapped[datetime.datetime | None]
    url: Mapped[str | None]
    # None if not known
    is_multi_sku: Mapped[bool | None]
    # Last time the retailer told which SKUs the product has, if any, or that it
    # doesn't exist.
    skus_checked: Mapped[datetime.datetime | None]
    # Last time getting that information failed.
    skus_check_failed: Mapped[datetime.datetime | None]

    skus: Mapped[list[_StorageSku]] = relationship(back_populates="product")
    category_links: Mapped[list[_StorageProductCategory]] = relationship(
        back_populates="product"
    )

    def __init__(
        self,
        name: str,
        code: str,
        is_in_clearance: bool,
        url: str,
        is_multi_sku: bool | None = None,
    ):
        self.name = name
        self.code = code
        self.is_in_clearance = is_in_clearance
        self.last_listed = datetime.datetime.now()
        self.url = url
        self.is_multi_sku = is_multi_sku

    def __repr__(self):
        props = {
            "name": self.name,
            "code": self.code,
            "is_in_clearance": self.is_in_clearance,
        }
        return str(props)


class _StorageSku(_Base):
    """A SKU belonging to a product."""

    __tablename__ = "skus"

    index: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str]
    formatted_code: Mapped[str | None]
    product_index: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("products_static.index"),
        index=True,
    )

    # Last time the retailer was asked for the price and answered, even without
    # giving one.
    price_checked: Mapped[datetime.datetime | None]
    # Last time asking for the price failed.
    price_check_failed: Mapped[datetime.datetime | None]

    product: Mapped[_StorageProduct] = relationship(back_populates="skus")

    samples: Mapped[list[_StorageProductSample]] = relationship(back_populates="sku")

    def __init__(
        self,
        code: str,
        formatted_code: str | None,
        product: _StorageProduct,
    ):
        self.code = code
        self.formatted_code = formatted_code
        self.product = product

    def __repr__(self):
        return (
            "_StorageSku("
            + ", ".join(
                [
                    f"code={self.code}",
                    f"formatted_code={self.formatted_code}",
                    f"product_index={self.product_index}",
                ]
            )
            + ")"
        )

    def _session(self) -> orm.Session:
        """Return the session this SKU belongs to, which must exist."""
        session = object_session(self)
        assert session is not None
        return session

    def get_recent_samples(self, days: int = 90) -> orm.Query[_StorageProductSample]:
        """Get samples from the last N days for this SKU."""
        session = self._session()
        cutoff = datetime.datetime.now() - datetime.timedelta(days=days)
        return (
            session.query(_StorageProductSample)
            .filter(
                _StorageProductSample.sku_index == self.index,
                _StorageProductSample.sample_time >= cutoff,
            )
            .order_by(_StorageProductSample.sample_time)
        )

    def get_price_stats(self) -> SkuPriceStats | None:
        """Get price statistics (current, all-time low, all-time high) in cents.

        Returns None if no samples exist.
        """
        session = self._session()
        result = (
            session.query(
                func.min(_StorageProductSample.price_cents),
                func.max(_StorageProductSample.price_cents),
            )
            .filter(_StorageProductSample.sku_index == self.index)
            .one()
        )

        if result[0] is None:
            return None

        # Get the most recent price
        latest = (
            session.query(_StorageProductSample.price_cents)
            .filter(_StorageProductSample.sku_index == self.index)
            .order_by(_StorageProductSample.sample_time.desc())
            .limit(1)
            .scalar()
        )

        return SkuPriceStats(
            current=latest,
            all_time_low=result[0],
            all_time_high=result[1],
        )


class _StorageProductSample(_Base):
    """A price sample for a SKU at a point in time."""

    __tablename__ = "samples"
    # The samples of a SKU are stored together, in order of time, and no other
    # index is needed: a sample takes about half the space.
    __table_args__ = {"sqlite_with_rowid": False}

    sku_index: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("skus.index"), primary_key=True, autoincrement=False
    )
    sample_time: Mapped[datetime.datetime] = mapped_column(
        _UnixTime, primary_key=True, autoincrement=False
    )
    in_promo: Mapped[bool]
    price_cents: Mapped[int]

    sku: Mapped[_StorageSku] = relationship(back_populates="samples")

    def __init__(
        self,
        price: decimal.Decimal,
        in_promo: bool,
        sku: _StorageSku,
        sample_time: datetime.datetime,
    ):
        self.price_cents = int(price * 100)
        self.in_promo = in_promo
        self.sample_time = sample_time
        self.sku = sku

    @property
    def price(self) -> decimal.Decimal:
        return decimal.Decimal(self.price_cents) / 100

    def __repr__(self):
        return (
            "_StorageProductSample("
            + ", ".join(
                [
                    f"sku_index={self.sku_index}",
                    f"sample_time={self.sample_time}",
                    f"price_cents={self.price_cents}",
                ]
            )
            + ")"
        )


class _StorageCategory(_Base):
    """A category of the retailer's category tree.

    Categories which disappear from the tree are kept: those currently in it are
    the ones having the latest `last_seen` time."""

    __tablename__ = "categories"

    index: Mapped[int] = mapped_column(primary_key=True)
    # ID given by the retailer.
    id: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    # None for a top level category.
    parent_index: Mapped[int | None] = mapped_column(
        sqlalchemy.ForeignKey("categories.index")
    )
    url: Mapped[str | None]
    first_seen: Mapped[datetime.datetime]
    last_seen: Mapped[datetime.datetime]
    # Last time all the pages of its products were obtained, complete.
    last_listed: Mapped[datetime.datetime | None]
    # Last time listing all of its pages left some incomplete.
    listing_failed: Mapped[datetime.datetime | None]
    # If a listing stopped before its last page: the page to go on from, whether
    # some earlier page was incomplete, and when this was recorded.
    resume_page: Mapped[int | None]
    resume_incomplete: Mapped[bool | None]
    resume_time: Mapped[datetime.datetime | None]

    parent: Mapped[_StorageCategory | None] = relationship(remote_side=[index])

    def clear_resume_point(self):
        self.resume_page = None
        self.resume_incomplete = None
        self.resume_time = None

    def __repr__(self) -> str:
        return f"_StorageCategory(id={self.id}, name={self.name})"


class _StorageProductCategory(_Base):
    """The observation of a product in the listing of a category.

    The ancestors of that category are not implied to have been observed, nor is
    the product known to still be in the category after `last_seen`."""

    __tablename__ = "product_categories"

    product_index: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("products_static.index"), primary_key=True
    )
    category_index: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("categories.index"), primary_key=True, index=True
    )
    first_seen: Mapped[datetime.datetime]
    last_seen: Mapped[datetime.datetime]

    product: Mapped[_StorageProduct] = relationship(back_populates="category_links")
    category: Mapped[_StorageCategory] = relationship()


class InvalidDatabaseRevisionException(Exception):
    """Raised when the database schema version doesn't match the expected revision."""

    def __init__(self, msg: str):
        super().__init__(f"Failed to validate database revision: {msg}")
        self._msg = msg


class DatabaseNotFoundException(Exception):
    """Raised when there is no database at the given path."""

    def __init__(self, path: str):
        super().__init__(f"No database at {path}")


class DatabaseCreationException(Exception):
    """Raised when a database can't be created."""

    def __init__(self, msg: str):
        super().__init__(f"Failed to create database: {msg}")


class DatabaseQueryException(Exception):
    """Raised when SQLite rejects a query."""


class DatabaseUpgradeException(Exception):
    """Raised when the database can't be upgraded."""

    def __init__(self, msg: str):
        super().__init__(f"Failed to upgrade database: {msg}")
        self._msg = msg


def _validate_product_code_format(product_code: str):
    """Validate that the given product code is in the expected format.

    If not, raise a ValueError.

    Codes are 7 digits followed by a letter.  Most end with "P".  "Q" was
    observed on pre-designed balloon bouquets, which are made of other SKUs.
    Their SKU codes end with "B".

    This meaning is inferred from the data.  In a listing of the "Home" category
    (2026-11-27), all 449 "Q" products had "balloon" in their name, the SKUs
    recorded for 447 of them ended with "B", and all 444 price samples gave the
    product type "PRE_DESIGNED_BALLOON_BOUQUET".  Most have a single SKU, but at
    least one has several.  It is not verified that the product and price queries
    accept "B" SKUs."""
    if not re.match(r"^\d{7}[PQ]$", product_code):
        raise ValueError(f"Wrong format for product code: {product_code}")


def _set_wal_mode(
    dbapi_connection: sqlite3.Connection, connection_record: _ConnectionRecord
):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.close()


def _disable_driver_transactions(
    dbapi_connection: sqlite3.Connection, connection_record: _ConnectionRecord
):
    # By default, the sqlite3 module does not open a transaction before DDL
    # statements, which would then be committed immediately.  Disable its
    # transaction handling, BEGIN is emitted by _begin_transaction.
    dbapi_connection.isolation_level = None


def _begin_transaction(connection: sqlalchemy.Connection):
    # IMMEDIATE takes the write lock right away, so that no other process can
    # modify the database while it is being upgraded.
    connection.exec_driver_sql("BEGIN IMMEDIATE")


def _is_up_to_date(path: str) -> bool:
    """Return whether the database is at the expected revision.

    Return False if it is at some other revision.  Raise
    DatabaseUpgradeException if it has no revision."""
    engine = sqlalchemy.create_engine("sqlite:///" + path)
    try:
        with engine.connect() as connection:
            revs = []
            if sqlalchemy.inspect(connection).has_table(_AlembicRevision.__tablename__):
                query = sqlalchemy.select(_AlembicRevision.version_num)
                revs = connection.execute(query).scalars().all()

            if not revs:
                raise DatabaseUpgradeException("database has no alembic revision")

            return revs == [ProductRepository.ALEMBIC_REVISION]
    finally:
        engine.dispose()


def _migrate(path: str, on_version_apply: Callable[..., None] | None = None):
    """Apply the migrations the database at `path` lacks, in a single
    transaction.

    If given, call `on_version_apply` after each of them, as described for the
    Alembic option of that name."""
    engine = sqlalchemy.create_engine("sqlite:///" + path)
    event.listen(engine, "connect", _disable_driver_transactions)
    event.listen(engine, "begin", _begin_transaction)

    try:
        config = alembic.config.Config()
        config.set_main_option("script_location", "canadiantracker:migrations")

        if on_version_apply is not None:
            config.attributes["on_version_apply"] = on_version_apply

        with engine.begin() as connection:
            config.attributes["connection"] = connection
            alembic.command.upgrade(config, ProductRepository.ALEMBIC_REVISION)
    finally:
        engine.dispose()


def create_database(path: str):
    """Create an empty database at `path`.

    Raise DatabaseCreationException if there is already a file there, or if the
    database can't be created."""
    path = os.path.abspath(path)
    try:
        # Fail if the file exists, so that it is never overwritten.
        with open(path, "x"):
            pass
    except FileExistsError as e:
        raise DatabaseCreationException(f"{path} already exists") from e
    except OSError as e:
        raise DatabaseCreationException(str(e)) from e

    success = False
    try:
        _migrate(path)
        success = True
    except Exception as e:
        raise DatabaseCreationException(str(e)) from e
    finally:
        # Don't leave an unusable file behind.
        if not success:
            os.remove(path)


def _log_migration(step: alembic.runtime.migration.MigrationInfo, **_: object):
    revision = step.up_revision
    assert isinstance(revision, alembic.script.Script)
    logger.info("Applied migration %s: %s", revision.revision, revision.doc)


def _vacuum(path: str):
    """Give back the unused space of the database at `path` to the file system.

    This is not necessary to use it: only log a warning on failure."""
    logger.info("Compacting database %s", path)
    try:
        # VACUUM can't run in a transaction: don't let the driver open one.
        with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as c:
            c.execute("VACUUM")
    except sqlite3.Error as e:
        logger.warning(f"Failed to compact the database: {e}")


def upgrade_database(path: str) -> bool:
    """Bring the existing database at `path` to the expected revision.

    Return False if it was already at that revision.  Otherwise, also compact
    it, as migrations can leave much unused space.

    All migrations are applied in a single transaction: on failure, raise
    DatabaseUpgradeException and leave the database as it was.  Raise
    DatabaseNotFoundException if there is no database."""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise DatabaseNotFoundException(path)

    try:
        if _is_up_to_date(path):
            return False

        logger.info("Upgrading database %s", path)
        _migrate(path, _log_migration)
    except DatabaseUpgradeException:
        raise
    except Exception as e:
        raise DatabaseUpgradeException(str(e)) from e

    _vacuum(path)
    return True


def _latest(
    *times: sqlalchemy.SQLColumnExpression[Any],
) -> sqlalchemy.ColumnElement[Any]:
    """The latest of some times, to order by.  Those all null come first."""
    # The max() of SQLite is null if any argument is.  The times are stored as
    # text, which the empty string precedes.
    never = sqlalchemy.literal_column("''", sqlalchemy.String)
    return func.max(*(func.coalesce(t, never) for t in times))


def _now() -> datetime.datetime:
    """The current local time, to the second as the samples have."""
    return datetime.datetime.now().replace(microsecond=0)


def _start_of_recent(num_days: int) -> datetime.datetime:
    """Return the start of the last `num_days` calendar days, today included."""
    # Count whole days, so that running at about the same time every day with a
    # value of 1 doesn't skip what was done slightly less than 24 hours earlier.
    first_day = datetime.date.today() - datetime.timedelta(days=num_days - 1)
    return datetime.datetime.combine(first_day, datetime.time.min)


class ProductRepository:
    """Repository for persisting and querying products, SKUs, and price samples."""

    ALEMBIC_REVISION = "d1b7e3f98a24"
    # Seconds between the commits made by commit_periodically().
    COMMIT_INTERVAL = 10.0
    # Age after which an unfinished listing of a category is not resumed.
    RESUME_MAX_AGE = datetime.timedelta(days=7)

    def __init__(self, path: str):
        path = os.path.abspath(path)
        # SQLite would create the file.
        if not os.path.isfile(path):
            raise DatabaseNotFoundException(path)

        db_url = "sqlite:///" + path
        logger.debug(f"Creating ProductRepository with url {db_url}")
        self._engine = sqlalchemy.create_engine(db_url, echo=False)

        event.listen(self._engine, "connect", _set_wal_mode)

        inspector: sqlalchemy.engine.reflection.Inspector = sqlalchemy.inspect(
            self._engine
        )
        if not inspector.has_table("alembic_version"):
            raise InvalidDatabaseRevisionException(
                "database is missing the alembic_version table"
            )

        # Keep the loaded objects usable after a commit, without querying each
        # of them again.
        self._session: orm.Session = orm.sessionmaker(
            bind=self._engine, expire_on_commit=False
        )()
        self._last_commit = time.monotonic()

        revs: list[_AlembicRevision] = self._session.query(_AlembicRevision).all()

        if len(revs) == 0:
            raise InvalidDatabaseRevisionException("table alembic_revision is empty")

        rev = revs[0].version_num
        if rev != self.ALEMBIC_REVISION:  # type: ignore[comparison-overlap]
            raise InvalidDatabaseRevisionException(
                f"expected {self.ALEMBIC_REVISION}, got {rev}"
            )

    def commit(self):
        self._session.commit()
        self._last_commit = time.monotonic()
        logger.debug("Committed the changes")

    def commit_periodically(self):
        """Commit if the last commit is older than COMMIT_INTERVAL seconds."""
        if time.monotonic() - self._last_commit >= self.COMMIT_INTERVAL:
            self.commit()

    def __del__(self):
        if hasattr(self, "_session"):
            self.commit()

    def products(self, codes: list[str] | None = None) -> orm.Query[_StorageProduct]:
        q = self._session.query(_StorageProduct)

        if codes is not None:
            for code in codes:
                _validate_product_code_format(code)

            q = q.filter(_StorageProduct.code.in_(codes))

        return q

    @property
    def skus(self) -> orm.Query[_StorageSku]:
        return self._session.query(_StorageSku)

    @property
    def categories(self) -> orm.Query[_StorageCategory]:
        return self._session.query(_StorageCategory)

    @property
    def samples(self) -> orm.Query[_StorageProductSample]:
        # Use "yield_per" to prevent SQLAlchemy from instantiting objects for
        # all samples at once.
        return self._session.query(_StorageProductSample).yield_per(10000)

    def flush(self):
        self._session.flush()

    def vacuum(self):
        # Vacuum can't be run during a transaction; complete the current
        # transaction before vacuuming.
        #
        # FIXME This may be a bit surprising, should the API ask that users
        # commit explicitly (adding a new method) to make sure they are aware
        # of the risks? 😏
        if self._session.in_transaction():
            self._session.commit()
        self._session.execute(sqlalchemy.text("VACUUM"))

    def counts(self) -> DatabaseCounts:
        return DatabaseCounts(
            products=self.products().count(),
            skus=self.skus.count(),
            samples=self._session.query(_StorageProductSample).count(),
            categories=self.categories.count(),
            product_categories=self._session.query(_StorageProductCategory).count(),
        )

    def products_needing_sku_scrape(
        self, older_than: int = 0
    ) -> orm.Query[_StorageProduct]:
        """Products whose SKUs are not known to be all present: all of them,
        except single-SKU products that have a SKU.  They come in the order of
        oldest_attempted_first().

        Unless `older_than` is 0, leave out those whose SKUs were checked in the
        last `older_than` calendar days, today included."""
        query = self.products().filter(
            sqlalchemy.or_(
                _StorageProduct.is_multi_sku.is_not(False),
                ~_StorageProduct.skus.any(),
            )
        )
        query = self.oldest_attempted_first(query)
        if older_than == 0:
            return query

        return query.filter(
            sqlalchemy.or_(
                _StorageProduct.skus_checked.is_(None),
                _StorageProduct.skus_checked < _start_of_recent(older_than),
            )
        )

    def needs_sku_scrape(self, product: _StorageProduct, older_than: int = 0) -> bool:
        """Whether the SKUs of `product` are not known to be all present, and were
        not checked in the last `older_than` calendar days, today included, if
        it is not 0.  See products_needing_sku_scrape()."""
        if product.is_multi_sku is False and product.skus:
            return False

        return (
            older_than == 0
            or product.skus_checked is None
            or product.skus_checked < _start_of_recent(older_than)
        )

    def oldest_attempted_first(
        self, query: orm.Query[_StorageProduct]
    ) -> orm.Query[_StorageProduct]:
        """Order a query of products by when checking their SKUs was last
        attempted, successfully or not: those never attempted first, then the
        longest ago first."""
        latest = _latest(
            _StorageProduct.skus_checked, _StorageProduct.skus_check_failed
        )
        return query.order_by(latest, _StorageProduct.index)

    def mark_skus_checked(self, product: _StorageProduct):
        """Record that the SKUs of `product` were just checked."""
        product.skus_checked = datetime.datetime.now()

    def mark_skus_check_failed(self, product: _StorageProduct):
        """Record that checking the SKUs of `product` just failed."""
        product.skus_check_failed = datetime.datetime.now()

    def skus_needing_price_scrape(self, older_than: int) -> orm.Query[_StorageSku]:
        """SKUs without a price sample from the last `older_than` calendar days,
        today included, and whose price was not checked during those days.  With
        0, all SKUs.  They come in the order of _oldest_price_attempt_first()."""
        query = self._oldest_price_attempt_first(self.skus)
        if older_than == 0:
            return query

        cutoff = _start_of_recent(older_than)
        return query.filter(
            ~_StorageSku.samples.any(_StorageProductSample.sample_time >= cutoff),
            sqlalchemy.or_(
                _StorageSku.price_checked.is_(None),
                _StorageSku.price_checked < cutoff,
            ),
        )

    def selected_skus(
        self, sku_codes: Collection[str], product_codes: Collection[str]
    ) -> orm.Query[_StorageSku]:
        """The SKUs having one of `sku_codes`, as well as those of the products
        having one of `product_codes`, in the order of _oldest_price_attempt_first()."""
        return self._oldest_price_attempt_first(self.skus).filter(
            sqlalchemy.or_(
                _StorageSku.code.in_(sku_codes),
                _StorageSku.product.has(_StorageProduct.code.in_(product_codes)),
            )
        )

    def _oldest_price_attempt_first(
        self, query: orm.Query[_StorageSku]
    ) -> orm.Query[_StorageSku]:
        """Order a query of SKUs by when getting their price was last attempted,
        successfully or not: those never attempted first, then the longest ago
        first."""
        # Listing the products gives samples without marking the SKUs as checked.
        # Convert to the text the other times are stored as.
        last_sample = (
            sqlalchemy.select(
                func.datetime(
                    func.max(_StorageProductSample.sample_time),
                    "unixepoch",
                    "localtime",
                    type_=sqlalchemy.String,
                )
            )
            .where(_StorageProductSample.sku_index == _StorageSku.index)
            .scalar_subquery()
        )
        latest = _latest(
            _StorageSku.price_checked, _StorageSku.price_check_failed, last_sample
        )
        return query.order_by(latest, _StorageSku.index)

    def mark_prices_checked(self, sku_codes: Collection[str]):
        """Record that the price of the SKUs `sku_codes` was just checked."""
        now = datetime.datetime.now()
        for sku in self.skus.filter(_StorageSku.code.in_(sku_codes)):
            sku.price_checked = now

    def mark_price_checks_failed(self, sku_codes: Collection[str]):
        """Record that getting the price of the SKUs `sku_codes` just failed."""
        now = datetime.datetime.now()
        for sku in self.skus.filter(_StorageSku.code.in_(sku_codes)):
            sku.price_check_failed = now

    def get_product_by_code(self, product_code: str) -> _StorageProduct | None:
        _validate_product_code_format(product_code)
        result = self.products().filter(_StorageProduct.code == product_code)
        return result.first() if result else None

    def get_sku_by_code(self, code: str) -> _StorageSku | None:
        result = self.skus.filter(_StorageSku.code == code)
        return result.first() if result else None

    def get_sku_by_formatted_code(self, sku_formatted_code: str) -> _StorageSku | None:
        result = self.skus.filter(_StorageSku.formatted_code == sku_formatted_code)
        return result.first() if result else None

    def add_product(
        self,
        code: str,
        name: str,
        is_in_clearance: bool,
        url: str,
        is_multi_sku: bool | None = None,
    ) -> ProductAddResult:
        """Add a product, or update it if it is already present.

        An `is_multi_sku` of None leaves any known value unchanged."""
        logger.debug("Attempting to add product: code = `%s`", code)
        _validate_product_code_format(code)
        entry = self._session.query(_StorageProduct).filter_by(code=code).first()
        logger.debug("Product %s present in storage", "is" if entry else "is not")

        if not entry:
            entry = _StorageProduct(name, code, is_in_clearance, url, is_multi_sku)
            self._session.add(entry)
            return ProductAddResult(entry, is_new=True, updated_fields=[])

        # update last listed time
        entry.last_listed = datetime.datetime.now()

        # Update URL, name and "in clearance" status, these can change over
        # time.
        updated_fields: list[str] = []
        if entry.url != url:
            entry.url = url
            updated_fields.append("url")

        if entry.name != name:
            entry.name = name
            updated_fields.append("name")

        if entry.is_in_clearance != is_in_clearance:
            entry.is_in_clearance = is_in_clearance
            updated_fields.append("is_in_clearance")

        if is_multi_sku is not None and entry.is_multi_sku != is_multi_sku:
            entry.is_multi_sku = is_multi_sku
            updated_fields.append("is_multi_sku")

        return ProductAddResult(entry, is_new=False, updated_fields=updated_fields)

    def add_sku(
        self, product: _StorageProduct, code: str, formatted_code: str | None
    ) -> SkuAddResult:
        sku_entry: _StorageSku | None = (
            self._session.query(_StorageSku).filter_by(code=code).first()
        )

        if sku_entry is None:
            logger.debug(
                f"  SKU {code} not present in storage, adding to {product.code}"
            )
            # Create a new sku entry.
            product_entry = self.get_product_by_code(product.code)
            assert product_entry is not None
            self._session.add(_StorageSku(code, formatted_code, product_entry))
            return SkuAddResult.NEW
        else:
            logger.debug(f"  SKU {code} is already present")
            if sku_entry.formatted_code is None:
                sku_entry.formatted_code = formatted_code

            if sku_entry.product.code != product.code:
                # A sku with this code already exists, but it is
                # associated with a different product. These kind of "migrations"
                # happen periodically when a sku is re-parented to a different
                # product (typically because it changed names). In this case,
                # edit the existing entry.
                logger.debug(
                    f"  SKU {code} is associated to a different product: previous product was '{sku_entry.product.name} ({sku_entry.product.code})', new product is '{product.name} ({product.code})'"
                )
                sku_entry.product = product
                return SkuAddResult.MOVED

            return SkuAddResult.UNCHANGED

    def add_product_price_sample(
        self,
        sku_code: str,
        price: decimal.Decimal,
        in_promo: bool,
        discard_equal: bool,
    ) -> PriceSampleAddResult:
        sku = self.get_sku_by_code(sku_code)
        assert sku

        # Samples have a precision of one second, and a SKU has one at most per
        # second.
        now = _now()
        last_samples = (
            self._session.query(_StorageProductSample)
            .filter(_StorageProductSample.sku_index == sku.index)
            .order_by(_StorageProductSample.sample_time.desc())
            .limit(2)
            .all()
        )
        previous_price = last_samples[0].price if last_samples else None
        if last_samples and last_samples[0].sample_time >= now:
            logger.debug(f"Sample of SKU {sku_code} rejected: already has one at {now}")
            return PriceSampleAddResult(
                previous_price, discarded_previous=False, rejected=True
            )

        redundant = False

        # Keep the sample starting each price interval, as well as the latest
        # one.  The last sample can therefore be discarded if it has the same
        # price as both the new one and the one preceding it.
        if discard_equal and len(last_samples) == 2:
            last, previous = last_samples
            redundant = price == last.price == previous.price
            logger.debug(
                f"last price={last.price}, new price={price}, redundant={redundant}"
            )

            if redundant:
                self._session.delete(last)

        logger.debug(
            f"Sample of SKU {sku_code}: price={price}, in_promo={in_promo}, "
            f"previous price={previous_price}, discarding previous={redundant}"
        )
        new_sample = _StorageProductSample(
            price=price, in_promo=in_promo, sku=sku, sample_time=now
        )
        self._session.add(new_sample)
        return PriceSampleAddResult(previous_price, discarded_previous=redundant)

    def sync_categories(self, categories: Iterable[CategoryInfo]) -> CategorySyncResult:
        """Record the category tree.  `categories` must contain all of it, parents
        coming before their subcategories."""
        now = datetime.datetime.now()
        result = CategorySyncResult()
        entries = {entry.id: entry for entry in self.categories}
        seen_ids: set[str] = set()

        for category in categories:
            parent = None
            if category.parent_id is not None:
                parent = entries[category.parent_id]

            entry = entries.get(category.id)
            if entry is None:
                entry = _StorageCategory(
                    id=category.id,
                    name=category.name,
                    parent=parent,
                    url=category.url,
                    first_seen=now,
                    last_seen=now,
                )
                self._session.add(entry)
                entries[category.id] = entry
                result.num_added += 1
            else:
                if entry.name != category.name:
                    entry.name = category.name
                    result.num_renamed += 1

                if entry.parent is not parent:
                    entry.parent = parent
                    result.num_moved += 1

                entry.url = category.url
                entry.last_seen = now

            seen_ids.add(category.id)

        result.num_absent = len(entries.keys() - seen_ids)
        return result

    def add_product_category(self, product: _StorageProduct, category_id: str) -> bool:
        """Record that a product was listed in a category, which must be known.

        Return whether this is the first time."""
        category = self.categories.filter(_StorageCategory.id == category_id).one()
        now = datetime.datetime.now()
        link = (
            self._session.query(_StorageProductCategory)
            .filter_by(product=product, category=category)
            .first()
        )

        if link is not None:
            link.last_seen = now
            return False

        self._session.add(
            _StorageProductCategory(
                product=product, category=category, first_seen=now, last_seen=now
            )
        )
        return True

    def recently_listed_category_ids(self, num_days: int) -> set[str]:
        """Return the IDs of the categories listed in the last `num_days`
        calendar days, today included, none if it is 0."""
        if num_days == 0:
            return set()

        recent = self.categories.filter(
            _StorageCategory.last_listed >= _start_of_recent(num_days)
        )
        return {category.id for category in recent}

    def category_attempt_times(self) -> dict[str, datetime.datetime]:
        """Return when listing each category was last attempted, successfully or
        not, by ID.  Those never attempted are left out."""
        result = {}
        for category in self.categories:
            times = [category.last_listed, category.listing_failed]
            known = [t for t in times if t is not None]
            if known:
                result[category.id] = max(known)

        return result

    def mark_category_listed(self, category_id: str):
        """Record that the products of a known category were just listed."""
        category = self.categories.filter_by(id=category_id).one()
        category.last_listed = datetime.datetime.now()
        category.clear_resume_point()

    def mark_category_listing_failed(self, category_id: str):
        """Record that listing the products of a known category just failed."""
        category = self.categories.filter_by(id=category_id).one()
        category.listing_failed = datetime.datetime.now()
        category.clear_resume_point()

    def category_resume_points(self) -> dict[str, triangle.ResumePoint]:
        """Return where to go on with the listings which stopped recently enough,
        by category ID."""
        cutoff = datetime.datetime.now() - self.RESUME_MAX_AGE
        recent = self.categories.filter(_StorageCategory.resume_time >= cutoff)
        result = {}
        for category in recent:
            assert category.resume_page is not None
            result[category.id] = triangle.ResumePoint(
                category.resume_page, bool(category.resume_incomplete)
            )

        return result

    def set_category_resume_point(self, category_id: str, point: triangle.ResumePoint):
        """Record where to go on with the listing of a known category."""
        category = self.categories.filter_by(id=category_id).one()
        category.resume_page = point.page
        category.resume_incomplete = point.incomplete
        category.resume_time = datetime.datetime.now()

    def delete_sample(self, sample: _StorageProductSample):
        self._session.delete(sample)


def get_product_repository_from_sqlite_file(path: str) -> ProductRepository:
    return ProductRepository(path)


# The tables holding the data, in the order they are listed.
DATA_TABLES = tuple(
    model.__tablename__
    for model in (
        _StorageProduct,
        _StorageSku,
        _StorageProductSample,
        _StorageCategory,
        _StorageProductCategory,
    )
)


def _where_clause(where: str | None) -> str:
    # On its own line, in case it ends with a comment.
    return "" if where is None else f" WHERE ({where}\n)"


def column_names(table_name: str) -> list[str]:
    """Return the names of the columns of a table of DATA_TABLES."""
    return [column.name for column in _Base.metadata.tables[table_name].columns]


class DatabaseReader:
    """Read the tables of a database, as stored, without ever modifying it."""

    def __init__(self, path: str):
        """Raise DatabaseNotFoundException if there is no database at `path`, and
        InvalidDatabaseRevisionException if it is not at the expected
        revision."""
        absolute_path = pathlib.Path(path).absolute()
        if not absolute_path.is_file():
            raise DatabaseNotFoundException(str(absolute_path))

        uri = absolute_path.as_uri() + "?mode=ro"
        self._engine = sqlalchemy.create_engine(
            "sqlite://", creator=lambda: sqlite3.connect(uri, uri=True)
        )

        try:
            with self._engine.connect() as connection:
                query = sqlalchemy.select(_AlembicRevision.version_num)
                revs = connection.execute(query).scalars().all()
        except sqlalchemy.exc.DatabaseError as e:
            raise InvalidDatabaseRevisionException(str(e.orig)) from e

        if revs != [ProductRepository.ALEMBIC_REVISION]:
            raise InvalidDatabaseRevisionException(
                f"expected {ProductRepository.ALEMBIC_REVISION}, "
                f"got {', '.join(map(str, revs)) or 'none'}"
            )

    def count(self, table_name: str, where: str | None = None) -> int:
        """Return the number of rows of a table of DATA_TABLES, or of those
        matching the SQL expression `where`.

        Raise DatabaseQueryException if SQLite rejects it."""
        query = f'SELECT count(*) FROM "{table_name}"{_where_clause(where)}'
        return self._query(query)[0][0]

    def read(
        self,
        table_name: str,
        limit: int = 0,
        offset: int = 0,
        from_end: bool = False,
        where: str | None = None,
        order_by: str | None = None,
    ) -> TableRows:
        """Return rows of a table of DATA_TABLES.

        Only consider those matching the SQL expression `where`, if given.  Order
        them by the terms of the SQL "ORDER BY" clause `order_by`, if given, then
        by primary key.  Skip `offset` rows, then return at most `limit` of them,
        or all if it is 0.  If `from_end` is True, count both from the end.

        Raise DatabaseQueryException if SQLite rejects `where` or `order_by`."""
        table = _Base.metadata.tables[table_name]
        columns = list(table.columns)
        total = self.count(table_name, where)

        num_rows = max(total - offset, 0)
        if limit != 0:
            num_rows = min(num_rows, limit)
        first_row = total - offset - num_rows if from_end else offset
        first_row = max(first_row, 0)

        order = [f'"{c.name}"' for c in table.primary_key]
        if order_by is not None:
            # On its own line, in case it ends with a comment.
            order.insert(0, f"{order_by}\n")

        # Plain SQL, so that the values are not converted.
        names = ", ".join(f'"{c.name}"' for c in columns)
        query = (
            f'SELECT {names} FROM "{table_name}"{_where_clause(where)} '
            f"ORDER BY {', '.join(order)} LIMIT ? OFFSET ?"
        )
        rows = self._query(query, (num_rows, first_row))

        return TableRows(
            columns=[
                TableColumn(
                    c.name, isinstance(c.type, (sqlalchemy.Integer, sqlalchemy.Boolean))
                )
                for c in columns
            ],
            rows=rows,
            first_row=first_row,
            total=total,
        )

    def _query(
        self, query: str, parameters: tuple[object, ...] = ()
    ) -> list[tuple[Any, ...]]:
        try:
            with self._engine.connect() as connection:
                result = connection.exec_driver_sql(query, parameters)
                return [tuple(row) for row in result]
        except sqlalchemy.exc.DBAPIError as e:
            raise DatabaseQueryException(str(e.orig)) from e
