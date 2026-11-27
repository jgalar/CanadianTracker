from collections.abc import Callable

import click

from canadiantracker import fetch, tjson, triangle
from canadiantracker.cli import api_format, utils


@click.group(name="api", short_help="explore the retailer's API")
def cli():
    """
    Send individual requests to the retailer's API and print the responses.

    The main information of the responses is shown in a human readable form.  Use
    the --raw option of the commands to get the complete response data instead.

    These commands don't use a database.
    """


_raw_option = click.option(
    "--raw", is_flag=True, help="Dump the response data as received"
)


def show_response(
    response: fetch.Response,
    raw: bool,
    formatter: Callable[[tjson.ObjVal], list[str]],
):
    """Print `response`, formatted using `formatter` unless `raw` is True.

    Exit with an error if the response status indicates a failure."""
    if raw or not response.ok:
        click.echo(response.text, nl=False)

    if not response.ok:
        raise click.ClickException(f"got status code {response.status_code}")

    if raw:
        return

    try:
        lines = formatter(response.json())
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        raise click.ClickException(
            f"unexpected response format ({e!r}), use --raw to see it"
        ) from e

    click.echo("\n".join(lines))


@cli.command(name="categories", short_help="show the category tree")
@_raw_option
def categories(raw: bool):
    """
    Show the category tree, with the ID of each category.
    """
    show_response(
        triangle.request_categories(utils.get_fetcher()),
        raw,
        api_format.format_categories,
    )


@cli.command(name="category-products", short_help="show the products of a category")
@click.option("--page", type=int, default=1, show_default=True, help="Page number")
@_raw_option
@click.argument("category_id")
def category_products(page: int, raw: bool, category_id: str):
    """
    Show one page of the products of the category CATEGORY_ID (e.g. DC0001337).
    """
    show_response(
        triangle.request_category_products(utils.get_fetcher(), category_id, page),
        raw,
        lambda r: api_format.format_category_products(r, page),
    )


@cli.command(name="product", short_help="show a product and its SKUs")
@_raw_option
@click.argument("product_code")
def product(raw: bool, product_code: str):
    """
    Show the description of the product PRODUCT_CODE (e.g. 1234567P) and its
    SKUs.
    """
    show_response(
        triangle.request_product_family(utils.get_fetcher(), product_code),
        raw,
        api_format.format_product,
    )


@cli.command(name="prices", short_help="show the price of some SKUs")
@_raw_option
@click.argument("sku_codes", nargs=-1, required=True)
def prices(raw: bool, sku_codes: tuple[str, ...]):
    """
    Show the price of the SKUs SKU_CODES (e.g. 1234567), at most 50 at a time.
    """
    show_response(
        triangle.request_price_availability(utils.get_fetcher(), sku_codes),
        raw,
        api_format.format_prices,
    )
