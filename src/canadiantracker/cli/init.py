import typer

from canadiantracker import storage
from canadiantracker.cli import utils


def init(db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH):
    """
    Create an empty database.

    This is the only command creating a database.  It fails if the file exists.
    """
    try:
        storage.create_database(db_path)
    except storage.DatabaseCreationException as e:
        utils.fail(str(e))

    typer.echo(f"Created database {db_path}")
