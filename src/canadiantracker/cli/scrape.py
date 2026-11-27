import logging
import re

import click
import sqlalchemy.exc

from canadiantracker import storage, triangle
from canadiantracker.cli import scrape_summary, utils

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
      - products: fetch the list of products and their static properties, as
        well as the SKU and price of those having a single SKU
      - skus: fetch the SKUs of the known products
      - prices: fetch the current price of the known SKUs

    The database is created or upgraded as needed.

    Use --help on any of the commands for more information on their role and options.
    """
    print_welcome()


def validate_category_levels(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> str | list[int] | None:
    """Parse the category levels argument, a comma-separated list of integers or
    "all".  Return the value unchanged if it is "all" or not given."""
    if value is None or value == "all":
        return value

    if not re.fullmatch(r"\d+(,\d+)*", value):
        raise click.BadParameter(
            'format must be "all" or a comma-separated list of integers'
        )

    return [int(x) for x in value.split(",")]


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
    "category_levels",
    type=str,
    callback=validate_category_levels,
    metavar="LEVELS",
    help='Comma-separated list of category levels to scrape, or "all" (the default)',
)
@click.argument("categories", nargs=-1)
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
    category_levels: str | list[int] | None,
    categories: tuple[str, ...],
    dev_max_categories: int,
    dev_max_pages_per_category: int,
):
    """
    Fetch static product properties.

    Products are listed from all categories, unless restricted to either those
    selected by CATEGORIES, or those of the levels selected with
    --category-levels.

    Each of CATEGORIES is one of the following, ID being a category ID as shown
    by "ct api categories".  Quote those containing "*" to protect them from the
    shell.

    \b
      ID       that category only
      ID/*     its immediate subcategories
      ID/**    its subcategories at any depth
      ID/*/*   the subcategories of its subcategories
      *        the top level categories
      **       all categories

    Example: DC0000001 'DC0000001/**' selects a category and all those under it.

    For products having a single SKU, also record that SKU and its price.

    The category tree is recorded, as well as the categories in whose listings
    each product is found.

    A summary is shown at the end, even if the scrape is interrupted.
    """
    if categories and category_levels is not None:
        raise click.UsageError(
            "CATEGORIES and --category-levels can't be used together"
        )

    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(db_path)
    incomplete_pages: list[str] = []
    summary = scrape_summary.ProductsSummary(counts_before=repository.counts())
    try:
        inventory = triangle.ProductInventory(
            utils.get_fetcher(),
            # None means all levels.
            category_levels_to_scrape=(
                category_levels if isinstance(category_levels, list) else None
            ),
            dev_max_categories=dev_max_categories,
            dev_max_pages_per_category=dev_max_pages_per_category,
            on_categories=_print_categories,
            on_page_count=_print_page_count,
            on_page=_print_page_progress,
            category_selectors=categories or None,
            stats=summary.listing,
            on_incomplete_page=lambda name, page, num_pages, num_products: (
                incomplete_pages.append(
                    f"category {name}, page {page}/{num_pages}: "
                    f"got {num_products} products"
                )
            ),
        )
    except triangle.InvalidCategorySelectorError as e:
        raise click.ClickException(str(e)) from e

    summary.category_sync = repository.sync_categories(inventory.iter_categories())

    # Products that could not be added, by code: a product can be listed in
    # several categories.
    failures: dict[str, str] = {}

    # Print the summary even if interrupted.
    outcome = "failed"
    try:
        for index, product in enumerate(inventory, start=1):
            summary.num_entries = index
            click.echo(f"  [{index}] {product.code} {product.name}")
            _add_product(repository, product, failures, summary)
        outcome = "completed"
    except KeyboardInterrupt:
        outcome = "interrupted"
        raise
    finally:
        _print_problems(f"{len(incomplete_pages)} incomplete page(s)", incomplete_pages)
        _print_problems(
            f"Failed to add {len(failures)} product(s)", list(failures.values())
        )
        _print_summary(repository, summary, outcome)


def _print_summary(
    repository: storage.ProductRepository,
    summary: scrape_summary.ProductsSummary,
    outcome: str,
):
    try:
        counts = repository.counts()
    except sqlalchemy.exc.SQLAlchemyError as e:
        # The error which ended the scrape can leave the database unusable.
        logger.warning(f"Failed to count the database entries: {e}")
        counts = None

    click.echo()
    for line in summary.format(outcome, counts):
        click.echo(line)


def _print_categories(categories: list[tuple[str, int]]):
    click.echo(f"Listing {len(categories)} categories:")
    for name, level in categories:
        click.echo(f"  {name} (level {level})")


def _print_page_count(name: str, num_pages: int, index: int, num_categories: int):
    click.echo(f"Counting pages [{index}/{num_categories}] {name}: {num_pages} page(s)")


def _print_page_progress(progress: triangle.PageProgress):
    percentage = 100 * progress.total_page // progress.num_total_pages
    click.echo(
        f"[page {progress.total_page}/{progress.num_total_pages}, {percentage}%] "
        f"Category {progress.category_name} "
        f"(level {progress.category_level}, "
        f"category {progress.category_index}/{progress.num_categories}, "
        f"page {progress.page}/{progress.num_pages})"
    )


def _add_product(
    repository: storage.ProductRepository,
    product: triangle.Product,
    failures: dict[str, str],
    summary: scrape_summary.ProductsSummary,
):
    """Add a product found when listing a category, as well as its SKU and price
    if known.  Record in `failures` if it can't be added."""
    try:
        result = repository.add_product(
            product.code,
            product.name,
            product.is_in_clearance,
            product.url,
            product.is_multi_sku,
        )
    except ValueError as e:
        message = (
            f"code=`{product.code}`, name=`{product.name}`, url=`{product.url}` : {e}"
        )
        logging.warning(f"Failed to add product: {message}")
        failures[product.code] = message
        summary.add_failure(product)
        return

    summary.add_product(product, result)

    if product.category_id is not None:
        is_new = repository.add_product_category(result.product, product.category_id)
        summary.add_product_category(product.code, product.category_id, is_new)

    if product.sku is None:
        return

    sku_result = repository.add_sku(
        result.product, product.sku.code, product.sku.formatted_code
    )
    summary.add_sku(product.sku.code, sku_result)

    if product.price is not None:
        price_result = repository.add_product_price_sample(
            product.sku.code,
            product.price,
            product.in_promo,
            product.raw_payload,
            discard_equal=True,
        )
        summary.add_price(product, price_result)


def _print_problems(title: str, problems: list[str]):
    """Print the list of the problems of a kind, if there are any."""
    if not problems:
        return

    click.echo(f"\n{title}:")
    for problem in problems:
        click.echo(f"  {problem}")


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

    Single-SKU products whose SKU is already known are skipped, unless selected
    with --products.
    """
    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(db_path)

    products_list: list[str] | None = None
    if products is not None:
        products_list = products.split(",")

    if products_list is None:
        products_query = repository.products_needing_sku_scrape()
    else:
        products_query = repository.products(codes=products_list)

    count = products_query.count()

    fetcher = utils.get_fetcher()

    for index, product in enumerate(products_query, start=1):
        click.echo(f"[{index}/{count}] {product.code} {product.name}")

        try:
            for sku in triangle.SkusInventory(fetcher, product.code):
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
    type=click.IntRange(min=0),
    metavar="DAYS",
    default=1,
    show_default=True,
    help="Skip SKUs having a price from the last DAYS calendar days, today included (0: skip none)",
)
@click.option(
    "--discard-equal",
    help="Discard the previous sample when it is not needed to record price changes",
    is_flag=True,
    show_default=True,
    default=True,
)
def scrape_prices(db_path: str, older_than: int, discard_equal: bool):
    """
    Fetch current product prices.
    """
    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(db_path)

    price_fetcher = triangle.PriceFetcher(
        utils.get_fetcher(),
        map(lambda s: s.code, repository.skus_needing_price_scrape(older_than)),
    )

    for index, info in enumerate(price_fetcher, start=1):
        # Some responses have null as the current price.
        if info.price is None:
            click.echo(f"[{index}] {info.code} no price")
            continue

        click.echo(f"[{index}] {info.code} ${info.price:.2f}")
        repository.add_product_price_sample(
            info.code, info.price, info.in_promo, info.raw_payload, discard_equal
        )
