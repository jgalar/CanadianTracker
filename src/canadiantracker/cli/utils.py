import sys

from canadiantracker import storage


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
