from collections.abc import Callable
from typing import Annotated

import typer

from canadiantracker import fetch, tjson, triangle
from canadiantracker.cli import api_format, utils

cli = typer.Typer(no_args_is_help=True, rich_markup_mode=None)


@cli.callback()
def api():
    """
    Send individual requests to the retailer's API and print the responses.

    The main information of the responses is shown in a human readable form.  Use
    the --raw option of the commands to get the complete response data instead.

    These commands don't use a database.
    """


_RawOption = Annotated[
    bool, typer.Option("--raw", help="Dump the response data as received")
]


def show_response(
    response: fetch.Response,
    raw: bool,
    formatter: Callable[[tjson.ObjVal], list[str]],
):
    """Print `response`, formatted using `formatter` unless `raw` is True.

    Exit with an error if the response status indicates a failure."""
    if raw or not response.ok:
        typer.echo(response.text, nl=False)

    if not response.ok:
        utils.fail(f"got status code {response.status_code}")

    if raw:
        return

    try:
        lines = formatter(response.json())
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        utils.fail(f"unexpected response format ({e!r}), use --raw to see it")

    typer.echo("\n".join(lines))


@cli.command(name="categories", short_help="show the category tree")
def categories(context: typer.Context, raw: _RawOption = False):
    """
    Show the category tree, with the ID of each category.
    """
    show_response(
        triangle.request_categories(utils.get_fetcher(context)),
        raw,
        api_format.format_categories,
    )


@cli.command(name="category-products", short_help="show the products of a category")
def category_products(
    context: typer.Context,
    category_id: Annotated[str, typer.Argument(metavar="CATEGORY_ID")],
    page: Annotated[int, typer.Option(help="Page number")] = 1,
    raw: _RawOption = False,
):
    """
    Show one page of the products of the category CATEGORY_ID (e.g. DC0001337).
    """
    show_response(
        triangle.request_category_products(
            utils.get_fetcher(context), category_id, page
        ),
        raw,
        lambda r: api_format.format_category_products(r, page),
    )


@cli.command(name="product", short_help="show a product and its SKUs")
def product(
    context: typer.Context,
    product_code: Annotated[str, typer.Argument(metavar="PRODUCT_CODE")],
    raw: _RawOption = False,
):
    """
    Show the description of the product PRODUCT_CODE (e.g. 1234567P) and its
    SKUs.
    """
    show_response(
        triangle.request_product_family(utils.get_fetcher(context), product_code),
        raw,
        api_format.format_product,
    )


@cli.command(name="prices", short_help="show the price of some SKUs")
def prices(
    context: typer.Context,
    sku_codes: Annotated[list[str], typer.Argument(metavar="SKU_CODES")],
    raw: _RawOption = False,
):
    """
    Show the price of the SKUs SKU_CODES (e.g. 1234567), at most 100 at a time.
    """
    show_response(
        triangle.request_price_availability(utils.get_fetcher(context), sku_codes),
        raw,
        api_format.format_prices,
    )
