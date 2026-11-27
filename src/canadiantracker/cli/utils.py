import sys
from dataclasses import dataclass

import click

from canadiantracker import fetch, storage


@dataclass
class FetchOptions:
    """The command line options related to fetching."""

    backend: str
    chromium_profile: str


def get_fetcher() -> fetch.Fetcher:
    """Create the fetcher selected on the command line.

    It is closed when the current command finishes."""
    context = click.get_current_context()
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
    path: str,
) -> storage.ProductRepository:
    """Like get_product_repository_from_sqlite_file_check_version, but first
    initialize or upgrade the database as needed."""
    try:
        storage.upgrade_database(path)
    except storage.DatabaseUpgradeException as e:
        print(e)
        sys.exit(1)

    return get_product_repository_from_sqlite_file_check_version(path)
