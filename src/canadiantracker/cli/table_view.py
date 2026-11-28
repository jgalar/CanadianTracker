"""Show the rows of a database table."""

import os

import rich.cells
import rich.table
import rich.text
import typer

from canadiantracker import storage
from canadiantracker.cli import console

# The columns whose values can be long, truncated to fit the terminal.
_LONG_COLUMNS = {"name", "url", "raw_payload"}
# A truncated column doesn't get narrower than this.
_MIN_LONG_WIDTH = 10
# Spaces between two columns.
_GAP = 2
_NULL = "NULL"


def show(data: storage.TableRows, full: bool):
    """Print `data` on stdout.

    On a terminal, truncate the long values to fit its width, or wrap them if
    `full` is True, and use a pager if the table doesn't fit its height.
    Elsewhere, print each row on one line, with complete values."""
    cells = [[_format(value) for value in row] for row in data.rows]

    if console.stdout.is_terminal:
        _show_on_terminal(data, cells, full)
    else:
        _show_plain(data, cells)


def _show_plain(data: storage.TableRows, cells: list[list[str]]):
    # Don't use Rich, which is slow and needs a lot of memory for large tables.
    header = [column.name for column in data.columns]
    widths = [
        (
            rich.cells.cell_len(name)
            if not cells
            else max(rich.cells.cell_len(row[i]) for row in [header, *cells])
        )
        for i, name in enumerate(header)
    ]

    for row in [header, *cells]:
        values: list[str] = []
        for column, value, width in zip(data.columns, row, widths):
            padding = " " * (width - rich.cells.cell_len(value))
            values.append(padding + value if column.is_numeric else value + padding)

        typer.echo((" " * _GAP).join(values).rstrip())

    typer.echo(_footer(data))


def _show_on_terminal(data: storage.TableRows, cells: list[list[str]], full: bool):
    output = console.stdout
    widths: list[int] = []
    headers: list[str] = []
    for i, column in enumerate(data.columns):
        value_width = max((rich.cells.cell_len(row[i]) for row in cells), default=0)
        # Split long column names over several lines, for narrow values.
        header = _wrap_name(column.name, value_width)
        headers.append(header)
        widths.append(max(value_width, *map(len, header.split("\n"))))

    long_widths = _fit_long_columns(
        data.columns, widths, output.width - _GAP * (len(widths) - 1)
    )

    table = rich.table.Table(box=None, padding=(0, _GAP, 0, 0), pad_edge=False)
    for i, column in enumerate(data.columns):
        truncate = i in long_widths and not full
        table.add_column(
            headers[i],
            justify="right" if column.is_numeric else "left",
            width=long_widths.get(i),
            # If the terminal is too narrow, wrap the other columns, to never
            # truncate their values.
            no_wrap=truncate,
            overflow="ellipsis" if truncate else "fold",
        )

    for row in cells:
        # Text, so that nothing is interpreted as markup.
        table.add_row(
            *(rich.text.Text(v, style="dim" if v == _NULL else "") for v in row)
        )

    def print_table():
        output.print(table)
        output.print(f"\n{_footer(data)}", highlight=False)

    # The header and the footer take a few lines.
    if len(cells) + 5 > output.height:
        # Make "less" show the colors.
        if "LESS" in os.environ:
            os.environ["LESS"] += " -R"

        with output.pager(styles=True):
            print_table()
    else:
        print_table()


def _wrap_name(name: str, width: int) -> str:
    """Break `name` after underscores, to make lines of at most `width`
    characters where possible."""
    lines = [""]
    for part in name.replace("_", "_ ").split():
        if lines[-1] and len(lines[-1]) + len(part) > width:
            lines.append("")

        lines[-1] += part

    return "\n".join(lines)


def _format(value: object) -> str:
    if value is None:
        return _NULL

    # Keep each value on one line.
    return str(value).replace("\r", "\\r").replace("\n", "\\n")


def _fit_long_columns(
    columns: list[storage.TableColumn], widths: list[int], available: int
) -> dict[int, int]:
    """Share the width not taken by the other columns between the long ones.

    Return their widths, by column index."""
    long = [i for i, column in enumerate(columns) if column.name in _LONG_COLUMNS]
    remaining = available - sum(w for i, w in enumerate(widths) if i not in long)

    result: dict[int, int] = {}
    # Starting with the narrowest, give each column an equal share of what
    # remains, or less if it doesn't need that much.
    for num_done, i in enumerate(sorted(long, key=lambda i: widths[i])):
        share = remaining // (len(long) - num_done)
        result[i] = min(widths[i], max(share, _MIN_LONG_WIDTH))
        remaining -= result[i]

    return result


def _footer(data: storage.TableRows) -> str:
    if not data.rows:
        return f"no rows shown, of {data.total}"

    last_row = data.first_row + len(data.rows)
    return f"rows {data.first_row + 1}-{last_row} of {data.total}"
