import json

import click

from canadiantracker import fetch, triangle
from canadiantracker.cli import utils


@click.group(name="api", short_help="explore the retailer's API")
def cli():
    """
    Send individual requests to the retailer's API and print the responses.

    These commands don't use a database.
    """


def dump_response(response: fetch.Response):
    """Print the body of `response`, indented if it is JSON.

    Exit with an error if the response status indicates a failure."""
    try:
        body = json.dumps(response.json(), indent=2, ensure_ascii=False)
    except ValueError:
        body = response.text

    click.echo(body)

    if not response.ok:
        raise click.ClickException(f"got status code {response.status_code}")


@cli.command(name="categories", short_help="dump the category tree")
def categories():
    """
    Dump the category tree.
    """
    dump_response(triangle.request_categories(utils.get_fetcher()))


@cli.command(name="category-products", short_help="dump the products of a category")
@click.option("--page", type=int, default=1, show_default=True, help="Page number")
@click.argument("category_id")
@click.argument("level", type=int)
def category_products(page: int, category_id: str, level: int):
    """
    Dump one page of the products of the category CATEGORY_ID, found at level
    LEVEL of the category tree (1 being the top level).
    """
    dump_response(
        triangle.request_category_products(
            utils.get_fetcher(), category_id, level, page
        )
    )


@cli.command(name="product", short_help="dump a product and its SKUs")
@click.argument("product_code")
def product(product_code: str):
    """
    Dump the description of the product PRODUCT_CODE (e.g. 1234567P), which
    includes its SKUs.
    """
    dump_response(triangle.request_product_family(utils.get_fetcher(), product_code))


@cli.command(name="prices", short_help="dump the price of some SKUs")
@click.argument("sku_codes", nargs=-1, required=True)
def prices(sku_codes: tuple[str, ...]):
    """
    Dump the price and availability of the SKUs SKU_CODES (e.g. 1234567), at most
    50 at a time.
    """
    dump_response(triangle.request_price_availability(utils.get_fetcher(), sku_codes))
