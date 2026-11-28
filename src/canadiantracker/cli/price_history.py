import decimal
import sys
from typing import Annotated, Literal

import typer

from canadiantracker import storage
from canadiantracker.cli import utils


def price_history(
    sku_code: Annotated[str, typer.Argument(metavar="SKU_CODE")],
    db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH,
    format: Annotated[
        Literal["plot", "json"],
        typer.Option(case_sensitive=False, help="Query output format"),
    ] = "json",
):
    """
    Print the price history of a SKU.
    """
    repository = utils.get_product_repository_from_sqlite_file_check_version(db_path)

    # Some SKUs have no formatted code.
    sku = repository.get_sku_by_formatted_code(sku_code) or repository.get_sku_by_code(
        sku_code
    )
    if sku is None:
        typer.echo(
            typer.style("Error: ", fg="red", bold=True)
            + "No SKU with code "
            + typer.style(sku_code, fg="white", bold=True)
        )
        sys.exit(1)

    if format == "json":
        json_history(sku)
    elif format == "plot":
        plot_history(sku)


def plot_history(sku: storage._StorageSku):
    import plotext as plt

    plt.datetime.set_datetime_form(date_form="%d/%m/%Y")  # type: ignore[attr-defined]

    prices = [float(sample.price) for sample in sku.samples]
    dates = [
        plt.datetime.datetime_to_string(sample.sample_time)  # type: ignore[attr-defined]
        for sample in sku.samples
    ]

    prices = []
    dates = []

    for index, sample in enumerate(sku.samples):
        formatted_date = plt.datetime.datetime_to_string(sample.sample_time)  # type: ignore[attr-defined]
        price = float(
            sample.price.quantize(
                decimal.Decimal(".01"), rounding=decimal.ROUND_HALF_EVEN
            )
        )
        if index == 0:
            dates.append(formatted_date)
            prices.append(price)
            continue

        # When a price changes, insert the previous price at the same date
        # to force plotext to show prices as "steps" rather than a line
        # connecting the prices.
        if price != prices[-1]:
            dates.append(formatted_date)
            prices.append(prices[-1])

        dates.append(formatted_date)
        prices.append(price)

    plt.canvas_color("black")
    plt.ticks_color("red")
    plt.axes_color("black")
    plt.plot_date(dates, prices, color="white")  # type: ignore[attr-defined]

    plt.title("Price history for {}".format(sku.product.name))
    plt.xlabel("Date")
    plt.ylabel("Price $")
    plt.show()


def json_history(sku: storage._StorageSku):
    import json

    # Since the json package doesn't allow us to dump from a generator and
    # we don't want to expand the whole query result into a temporary list,
    # we generate the array's brackets and commas and serialize the elements
    # one by one.
    print("[", end="")
    for index, sample in enumerate(sku.samples):
        if index > 0:
            print(", ", end="")

        print(
            json.dumps(
                {
                    "datetime": sample.sample_time.isoformat(),
                    "price": "{:.2f}".format(sample.price),
                },
            ),
            end="",
        )
    print("]")
