import logging
import sys
from dataclasses import dataclass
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


DbPathOption = Annotated[
    str,
    typer.Option("--db-path", metavar="PATH", help="Path to sqlite db instance"),
]


def fail(message: str) -> NoReturn:
    """Print the error `message` and exit with a failure status."""
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(1)


def get_fetcher(context: typer.Context) -> fetch.Fetcher:
    """Create the fetcher selected on the command line.

    It is closed when the current command finishes."""
    options = context.find_object(FetchOptions)
    assert options is not None

    fetcher: fetch.Fetcher
    if options.backend == "chromium":
        fetcher = fetch.ChromiumFetcher(options.chromium_profile)
    else:
        fetcher = fetch.CurlFetcher()

    context.call_on_close(fetcher.close)
    return fetcher


def get_product_repository_from_sqlite_file_check_version(
    path: str,
) -> storage.ProductRepository:
    try:
        return storage.get_product_repository_from_sqlite_file(path)
    except storage.InvalidDatabaseRevisionException as e:
        print(e)
        print()
        print("Make sure the database is at the latest revision.")
        sys.exit(1)


def get_product_repository_from_sqlite_file_auto_upgrade(
    context: typer.Context,
    path: str,
) -> storage.ProductRepository:
    """Like get_product_repository_from_sqlite_file_check_version, but first
    initialize or upgrade the database as needed.

    The changes are committed when the current command finishes, even if it
    fails or is interrupted."""
    try:
        storage.upgrade_database(path)
    except storage.DatabaseUpgradeException as e:
        print(e)
        sys.exit(1)

    repository = get_product_repository_from_sqlite_file_check_version(path)

    # Don't rely on the destruction of the repository to commit: its session can
    # be finalized first, which rolls the changes back.
    def commit():
        try:
            repository.commit()
        except sqlalchemy.exc.SQLAlchemyError as e:
            # Don't hide the error which ended the command.
            logger.warning(f"Failed to commit the changes: {e}")

    context.call_on_close(commit)
    return repository
