from typing import Annotated

import typer

from canadiantracker import storage
from canadiantracker.cli import table_view, utils

cli = typer.Typer(no_args_is_help=True, rich_markup_mode=None)

# The name of the command showing each table.
_COMMAND_NAMES = {
    "products_static": "products",
    "skus": "skus",
    "samples": "samples",
    "categories": "categories",
    "product_categories": "product-categories",
}

_LimitOption = Annotated[
    int, typer.Option(min=0, help="Maximum number of rows to show (0: all)")
]
_OffsetOption = Annotated[int, typer.Option(min=0, help="Number of rows to skip")]
_TailOption = Annotated[
    bool,
    typer.Option(
        "--tail", help="Show the last rows, --offset skipping rows from the end"
    ),
]
_FullOption = Annotated[
    bool, typer.Option("--full", help="Wrap the long values instead of truncating")
]


@cli.callback()
def db():
    """
    Show the contents of a database, without modifying it.

    The values are shown as stored, in primary key order.  On a terminal, long
    values are truncated and long outputs go through a pager.
    """


@cli.command(name="tables", short_help="list the tables")
def tables(db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH):
    """
    List the tables, with their number of rows and the command showing them.
    """
    reader = utils.get_database_reader(db_path)
    rows: list[tuple[object, ...]] = [
        (name, reader.count(name), f"ct db {_COMMAND_NAMES[name]}")
        for name in storage.DATA_TABLES
    ]
    columns = [
        storage.TableColumn("table", False),
        storage.TableColumn("rows", True),
        storage.TableColumn("command", False),
    ]
    table_view.show(
        storage.TableRows(columns, rows, first_row=0, total=len(rows)), full=False
    )


def _add_table_command(table_name: str):
    """Add the command showing the table `table_name`."""

    def command(
        db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH,
        limit: _LimitOption = 100,
        offset: _OffsetOption = 0,
        tail: _TailOption = False,
        full: _FullOption = False,
    ):
        reader = utils.get_database_reader(db_path)
        table_view.show(reader.read(table_name, limit, offset, tail), full)

    name = _COMMAND_NAMES[table_name]
    cli.command(
        name=name,
        short_help=f"show the {table_name} table",
        help=f"Show the rows of the {table_name} table.",
    )(command)


_add_table_command("products_static")
_add_table_command("skus")


@cli.command(name="samples", short_help="show the samples table")
def samples(
    db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH,
    limit: _LimitOption = 100,
    offset: _OffsetOption = 0,
    tail: _TailOption = False,
    full: _FullOption = False,
    raw_payload: Annotated[
        bool, typer.Option("--raw-payload", help="Show the raw_payload column")
    ] = False,
):
    """
    Show the rows of the samples table.
    """
    reader = utils.get_database_reader(db_path)
    excluded = () if raw_payload else ("raw_payload",)
    table_view.show(reader.read("samples", limit, offset, tail, excluded), full)


_add_table_command("categories")
_add_table_command("product_categories")
