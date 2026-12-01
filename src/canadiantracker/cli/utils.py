import contextlib
import logging
import signal
from collections.abc import Iterator
from dataclasses import dataclass
from types import FrameType
from typing import Annotated, NoReturn

import sqlalchemy.exc
import typer

from canadiantracker import fetch, storage

logger = logging.getLogger(__name__)


@dataclass
class FetchOptions:
    """The command line options related to fetching."""

    backend: str
    chromium_profile: str
    request_interval: float


DEFAULT_DB_PATH = "inventory.sqlite"

DbPathOption = Annotated[
    str,
    typer.Option(
        "--db-path",
        metavar="PATH",
        envvar="CT_DB_PATH",
        help="Path to sqlite db instance",
    ),
]


def fail(message: str) -> NoReturn:
    """Print the error `message` and exit with a failure status."""
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(1)


@contextlib.contextmanager
def delayed_interrupt() -> Iterator[None]:
    """Delay the effect of Ctrl-C until the end of the block.

    Use around database writes: interrupting a flush rolls back the whole
    transaction, losing all the changes not committed yet."""
    interrupted = False

    def handle_sigint(signo: int, frame: FrameType | None):
        nonlocal interrupted
        interrupted = True

    previous_handler = signal.signal(signal.SIGINT, handle_sigint)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous_handler)
        if interrupted:
            signal.raise_signal(signal.SIGINT)


@contextlib.contextmanager
def database_write(repository: storage.ProductRepository) -> Iterator[None]:
    """Make the changes of the block, which must be consistent by themselves.

    Ctrl-C is delayed until they are made.  They are committed along with the
    previous ones from time to time, so that little is lost if the program dies."""
    with delayed_interrupt():
        yield
        repository.flush()
        repository.commit_periodically()


def get_fetcher(
    context: typer.Context, max_requests: int = 0, max_minutes: float = 0
) -> fetch.Fetcher:
    """Create the fetcher selected on the command line.

    Unless they are 0, limit the number of requests it sends to `max_requests`,
    and the time during which it sends them to `max_minutes`.

    It is closed when the current command finishes."""
    options = context.find_object(FetchOptions)
    assert options is not None

    fetcher: fetch.Fetcher
    if options.backend == "chromium":
        fetcher = fetch.ChromiumFetcher(options.chromium_profile)
    else:
        fetcher = fetch.CurlFetcher()

    fetcher = fetch.ThrottledFetcher(
        fetcher,
        options.request_interval,
        max_requests=max_requests,
        max_duration=60 * max_minutes,
    )

    context.call_on_close(fetcher.close)
    return fetcher


def _fail_database_not_found(
    error: storage.DatabaseNotFoundException,
) -> NoReturn:
    fail(f'{error}.  Create one with "ct init", or select one with --db-path.')


def _fail_invalid_revision(
    error: storage.InvalidDatabaseRevisionException,
) -> NoReturn:
    fail(f'{error}\n\nIf the database is outdated, upgrade it with "ct upgrade".')


def upgrade_database(path: str) -> bool:
    """Upgrade the database at `path` if needed, and return whether it was."""
    try:
        return storage.upgrade_database(path)
    except storage.DatabaseNotFoundException as e:
        _fail_database_not_found(e)
    except storage.DatabaseUpgradeException as e:
        fail(str(e))


def get_database_reader(path: str) -> storage.DatabaseReader:
    try:
        return storage.DatabaseReader(path)
    except storage.DatabaseNotFoundException as e:
        _fail_database_not_found(e)
    except storage.InvalidDatabaseRevisionException as e:
        _fail_invalid_revision(e)


def get_product_repository_from_sqlite_file_check_version(
    path: str,
) -> storage.ProductRepository:
    try:
        return storage.get_product_repository_from_sqlite_file(path)
    except storage.DatabaseNotFoundException as e:
        _fail_database_not_found(e)
    except storage.InvalidDatabaseRevisionException as e:
        _fail_invalid_revision(e)


def get_product_repository_from_sqlite_file_auto_upgrade(
    context: typer.Context,
    path: str,
) -> storage.ProductRepository:
    """Like get_product_repository_from_sqlite_file_check_version, but first
    upgrade the database as needed.

    The remaining changes are committed when the current command finishes, even if
    it fails or is interrupted."""
    upgrade_database(path)
    repository = get_product_repository_from_sqlite_file_check_version(path)

    # Don't rely on the destruction of the repository to commit: its session can
    # be finalized first, which rolls the changes back.
    def commit():
        try:
            with delayed_interrupt():
                repository.commit()
        except sqlalchemy.exc.SQLAlchemyError as e:
            # Don't hide the error which ended the command.
            logger.warning(f"Failed to commit the changes: {e}")

    context.call_on_close(commit)
    return repository
