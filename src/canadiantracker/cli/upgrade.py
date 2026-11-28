import typer

from canadiantracker.cli import utils


def upgrade(db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH):
    """
    Upgrade the schema of a database, if it is outdated.

    A failed upgrade leaves the database unchanged.
    """
    if utils.upgrade_database(db_path):
        typer.echo(f"Upgraded database {db_path}")
    else:
        typer.echo(f"Database {db_path} is already up to date")
