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

# Arguments of an example of each command.
_EXAMPLES = {
    "products_static": """--where "name LIKE '%drill%'" --order-by name""",
    "skus": """--where "price_check_failed IS NOT NULL" --order-by code""",
    "samples": '''--where "price_cents < 500" --order-by "sample_time DESC"''',
    "categories": """--where "last_listed IS NULL" --order-by name""",
    "product_categories": '''--order-by "first_seen DESC"''',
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
_WhereOption = Annotated[
    str | None,
    typer.Option(
        metavar="CONDITION",
        help="Only show the rows matching this SQL expression",
    ),
]
_OrderByOption = Annotated[
    str | None,
    typer.Option(
        metavar="TERMS",
        help='Sort the rows, as with the SQL "ORDER BY" clause',
    ),
]
_FullOption = Annotated[
    bool, typer.Option("--full", help="Wrap the long values instead of truncating")
]


@cli.callback()
def db():
    """
    Show the contents of a database, without modifying it.

    The values are shown as stored, in primary key order unless sorted otherwise.
    On a terminal, long values are truncated and long outputs go through a
    pager.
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
        where: _WhereOption = None,
        order_by: _OrderByOption = None,
    ):
        reader = utils.get_database_reader(db_path)
        try:
            data = reader.read(table_name, limit, offset, tail, where, order_by)
        except storage.DatabaseQueryException as e:
            utils.fail(str(e))

        table_view.show(data, full)

    name = _COMMAND_NAMES[table_name]
    columns = ", ".join(storage.column_names(table_name))
    # "\b" keeps the paragraph following it as is.
    help_text = f"""Show the rows of the {table_name} table.

    --where and --order-by take SQL, as understood by SQLite, using the columns of
    the table: {columns}.  Quote "index", an SQL keyword.

    \b
    Example:
      ct db {name} {_EXAMPLES[table_name]}
    """
    cli.command(name=name, short_help=f"show the {table_name} table", help=help_text)(
        command
    )


_add_table_command("products_static")
_add_table_command("skus")


_add_table_command("samples")
_add_table_command("categories")
_add_table_command("product_categories")
