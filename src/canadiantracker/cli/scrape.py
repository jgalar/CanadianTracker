import logging
import re
import textwrap

import click

from canadiantracker import triangle
from canadiantracker.cli import utils

logger = logging.getLogger(__name__)


def print_welcome():
    click.echo(
        click.style(
            "Bienvenue chez Canadian Scraper",
            fg="green",
            bold=True,
        )
        + " / "
        + click.style(
            "Welcome to Canadian Scraper",
            fg="red",
            bold=True,
        )
    )


@click.group(name="scrape", short_help="fetch data from the retailer")
def cli():
    """
    Fetch the inventory and prices from the retailer.

    \b
    Due to the design of the Canadian Tire API and its relatively poor
    performance, this is done in multiple steps, to be run in this order:
      - products: fetch the list of products and their static properties
      - skus: fetch the SKUs of the known products
      - prices: fetch the current price of the known SKUs

    The database is created or upgraded as needed.

    Use --help on any of the commands for more information on their role and options.
    """
    print_welcome()


def validate_category_levels(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> str | None:
    """Validate that the category levels argument is a comma-separated list of
    integers."""
    if value is not None and not re.match(r"\d+(,\d+)*", value):
        raise click.BadParameter("format must be a comma-separated list of integers")

    return value


@cli.command(name="products", short_help="fetch static product properties")
@click.option(
    "--db-path",
    required=True,
    type=click.Path(),
    metavar="PATH",
    help="Path to sqlite db instance",
)
@click.option(
    "--category-levels",
    "opt_category_levels",
    type=str,
    callback=validate_category_levels,
    default=None,
    metavar="LEVELS",
    help="Comma-separated list of category levels to scrape",
)
@click.option(
    "--dev-max-categories",
    type=int,
    default=0,
    help="Maximum number of categories to fetch (developer option)",
    metavar="NUM",
)
@click.option(
    "--dev-max-pages-per-category",
    default=0,
    type=int,
    help="Maximum number of pages to fetch per category (developer option)",
    metavar="NUM",
)
def scrape_products(
    db_path: str,
    opt_category_levels: str | None,
    dev_max_categories: int,
    dev_max_pages_per_category: int,
):
    """
    Fetch static product properties.
    """

    category_levels: list[int] | None = None
    if opt_category_levels is not None:
        category_levels = [int(x) for x in opt_category_levels.split(",")]

    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(db_path)
    inventory = triangle.ProductInventory(
        category_levels_to_scrape=category_levels,
        dev_max_categories=dev_max_categories,
        dev_max_pages_per_category=dev_max_pages_per_category,
    )

    progress_bar_settings = {
        "label": "Scraping inventory",
        "show_pos": True,
        "item_show_func": lambda p: (
            textwrap.shorten(p.name, width=32, placeholder="...") if p else None
        ),
    }

    if logging.root.level == logging.DEBUG:
        # Deactivate progress bar in debug mode since its updates make the
        # output very spammy
        progress_bar_settings["bar_template"] = ""

    with click.progressbar(inventory, **progress_bar_settings) as bar_wrapper:
        for product in bar_wrapper:
            try:
                repository.add_product(
                    product.code, product.name, product.is_in_clearance, product.url
                )
            except ValueError as e:
                logging.warning(
                    f"Failed to add product: code=`{product.code}`, name=`{product.name}`, url=`{product.url}` : {e}"
                )
                continue


@cli.command(name="skus", short_help="fetch product SKUs")
@click.option(
    "--db-path",
    required=True,
    type=click.Path(),
    metavar="PATH",
    help="Path to sqlite db instance",
)
@click.option(
    "--products",
    type=str,
    default=None,
    metavar="PRODUCTS",
    help="Comma-separated list of product codes to scrape SKUs for",
)
def scrape_skus(db_path: str, products: str | None):
    """
    Fetch product SKUs.
    """
    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(db_path)

    products_list: list[str] | None = None
    if products is not None:
        products_list = products.split(",")

    progress_bar_settings = {
        "label": "Scraping SKUs",
        "show_pos": True,
        "item_show_func": lambda p: (
            textwrap.shorten(p.code, width=32, placeholder="...") if p else None
        ),
        "length": repository.products().count(),
    }

    if logging.root.level == logging.DEBUG:
        # Deactivate progress bar in debug mode since its updates make the
        # output very spammy
        progress_bar_settings["bar_template"] = ""

    with click.progressbar(
        repository.products(codes=products_list), **progress_bar_settings
    ) as products_wrapper:
        for _i, product in enumerate(products_wrapper):
            try:
                for sku in triangle.SkusInventory(product.code):
                    repository.add_sku(product, sku.code, sku.formatted_code)
            except triangle.NoSuchProductException:
                logger.debug(f"Product {product} no longer exists")
            except triangle.UnknownProductErrorException:
                logger.debug(f"Unknown error while getting product {product}")


@cli.command(name="prices", short_help="fetch current product prices")
@click.option(
    "--db-path",
    required=True,
    type=click.Path(),
    metavar="PATH",
    help="Path to sqlite db instance",
)
@click.option(
    "--older-than",
    type=int,
    metavar="DAYS",
    default=1,
    show_default=True,
    help="Only scrape prices for products that were not updated in the last N days (ignored for the moment)",
)
@click.option(
    "--discard-equal",
    help="Discard the previous last samples when equal to new samples",
    is_flag=True,
    show_default=True,
    default=True,
)
def scrape_prices(db_path: str, older_than: int, discard_equal: bool):
    """
    Fetch current product prices.
    """
    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(db_path)

    progress_bar_settings = {
        "label": "Scraping prices",
        "show_pos": True,
        "item_show_func": lambda p: (
            textwrap.shorten(p.code, width=32, placeholder="...") if p else None
        ),
    }

    if logging.root.level == logging.DEBUG:
        # Deactivate progress bar in debug mode since its updates make the
        # output very spammy
        progress_bar_settings["bar_template"] = ""

    with click.progressbar(
        repository.skus, length=repository.skus.count(), **progress_bar_settings
    ) as skus:
        price_fetcher = triangle.PriceFetcher(map(lambda s: s.code, skus))

        for info in price_fetcher:
            # Some responses have null as the current price.
            if info.price is None:
                continue

            repository.add_product_price_sample(
                info.code, info.price, info.in_promo, info.raw_payload, discard_equal
            )
