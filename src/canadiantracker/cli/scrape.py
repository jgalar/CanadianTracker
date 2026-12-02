import logging
import re
from collections.abc import Sequence
from typing import Annotated

import sqlalchemy.exc
import typer

from canadiantracker import fetch, storage, triangle
from canadiantracker.cli import run_log, scrape_progress, scrape_summary, utils

logger = logging.getLogger(__name__)

cli = typer.Typer(no_args_is_help=True, rich_markup_mode=None)


_MaxRequestsOption = Annotated[
    int,
    typer.Option(
        min=0,
        metavar="NUM",
        help="Stop after sending NUM requests, retries included (0: no limit)",
    ),
]

_MaxDurationOption = Annotated[
    float,
    typer.Option(
        min=0,
        metavar="MINUTES",
        help="Stop sending requests after MINUTES minutes (0: no limit)",
    ),
]

# Outcome of a scrape stopped by one of these options.
_LIMITED_OUTCOME = "stopped at its limit"


def print_welcome():
    typer.echo(
        typer.style(
            "Bienvenue chez Canadian Scraper",
            fg="green",
            bold=True,
        )
        + " / "
        + typer.style(
            "Welcome to Canadian Scraper",
            fg="red",
            bold=True,
        )
    )


@cli.callback()
def scrape():
    """
    Fetch the inventory and prices from the retailer.

    \b
    Due to the design of the Canadian Tire API and its relatively poor
    performance, this is done in two steps, to be run in this order:
      - products: fetch the list of products and their static properties, as
        well as their SKUs, and the price of those having a single SKU
      - prices: fetch the current price of the known SKUs

    The skus command fetches the SKUs of known products, for those which
    the products step didn't reach.

    The database, created with "ct init", is upgraded as needed.  Only one of
    these commands can run on a database at a time.

    Use --help on any of the commands for more information on their role and options.
    """
    print_welcome()


def _parse_category_levels(value: str | None) -> list[int] | None:
    """Parse the category levels option, a comma-separated list of integers or
    "all".  Return None, meaning all levels, if it is "all" or not given."""
    if value is None or value == "all":
        return None

    if not re.fullmatch(r"\d+(,\d+)*", value):
        raise typer.BadParameter(
            'format must be "all" or a comma-separated list of integers',
            param_hint="'--category-levels'",
        )

    return [int(x) for x in value.split(",")]


@cli.command(
    name="products",
    cls=run_log.LoggedCommand,
    short_help="fetch static product properties",
)
def scrape_products(
    context: typer.Context,
    categories: Annotated[
        list[str] | None, typer.Argument(metavar="CATEGORIES")
    ] = None,
    db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH,
    category_levels: Annotated[
        str | None,
        typer.Option(
            metavar="LEVELS",
            help="Comma-separated list of category levels to scrape, "
            'or "all" (the default)',
        ),
    ] = None,
    older_than: Annotated[
        int,
        typer.Option(
            min=0,
            metavar="DAYS",
            help="Skip categories completely listed in the last DAYS calendar "
            "days, today included (0: skip none)",
        ),
    ] = 0,
    skus: Annotated[
        bool,
        typer.Option(
            "--skus/--no-skus",
            help="Whether to fetch the SKUs of the multi-SKU products listed",
        ),
    ] = True,
    skus_older_than: Annotated[
        int,
        typer.Option(
            min=0,
            metavar="DAYS",
            help="Don't fetch the SKUs of the products checked in the last DAYS "
            "calendar days, today included (0: fetch all)",
        ),
    ] = 7,
    max_requests: _MaxRequestsOption = 0,
    max_duration: _MaxDurationOption = 0,
    dev_max_categories: Annotated[
        int,
        typer.Option(
            metavar="NUM",
            help="Maximum number of categories to fetch (developer option)",
        ),
    ] = 0,
    dev_max_pages_per_category: Annotated[
        int,
        typer.Option(
            metavar="NUM",
            help="Maximum number of pages to fetch per category (developer option)",
        ),
    ] = 0,
):
    """
    Fetch static product properties.

    Products are listed from all categories, unless restricted to either those
    selected by CATEGORIES, or those of the levels selected with
    --category-levels.  Those never attempted come first, then those whose
    listing was attempted the longest ago.  Before all of these come those whose
    listing stopped partway in the last 7 days: it is resumed from there.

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

    To resume a scrape which didn't finish today, use --older-than 1 to skip the
    categories already listed.  Listings vary from one time to the next, so
    listing a category again can find more products.

    For products having a single SKU, also record that SKU and its price.  For
    the others, fetch their SKUs, as "ct scrape skus" does, unless the SKUs were
    checked recently (see --skus-older-than) or --no-skus is given.  The limits
    (--max-requests, --max-duration) cover these requests too.

    The category tree is recorded, as well as the categories in whose listings
    each product is found.

    On a terminal, progress bars are shown.  Use "ct -d" to also see the
    categories, pages and products listed.

    A summary is shown at the end, even if the scrape is interrupted.  The scrape
    stops if the retailer keeps refusing the requests, or if the format of its
    responses seems to have changed.
    """
    levels = _parse_category_levels(category_levels)
    if categories and category_levels is not None:
        raise typer.BadParameter(
            "can't be used with --category-levels", param_hint="'CATEGORIES'"
        )

    utils.start_run_log(context, db_path, "products")
    utils.lock_database(context, db_path)
    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(
        context, db_path
    )
    # With a limit, don't spend it on counting the pages of categories that may
    # not get listed.
    count_pages_first = max_requests == 0 and max_duration == 0
    incomplete_pages: list[str] = []
    summary = scrape_summary.ProductsSummary(counts_before=repository.counts())
    progress = scrape_progress.ProductsProgress(count_pages_first)
    fetcher = utils.get_fetcher(context, max_requests, max_duration)
    sku_scraper = None
    if skus:
        summary.skus_fetch = scrape_summary.SkusSummary(num_products=0)
        sku_scraper = _SkuScraper(repository, fetcher, summary.skus_fetch)

    def mark_listed(category_id: str):
        with utils.database_write(repository):
            repository.mark_category_listed(category_id)

    def mark_listing_failed(category_id: str):
        with utils.database_write(repository):
            repository.mark_category_listing_failed(category_id)

    def save_progress(category_id: str, point: triangle.ResumePoint):
        with utils.database_write(repository):
            repository.set_category_resume_point(category_id, point)

    try:
        inventory = triangle.ProductInventory(
            fetcher,
            category_levels_to_scrape=levels,
            dev_max_categories=dev_max_categories,
            dev_max_pages_per_category=dev_max_pages_per_category,
            on_categories=progress.on_categories,
            on_page_count=progress.on_page_count,
            on_page=progress.on_page,
            category_selectors=categories or None,
            stats=summary.listing,
            skipped_category_ids=repository.recently_listed_category_ids(older_than),
            on_category_listed=mark_listed,
            category_attempt_times=repository.category_attempt_times(),
            on_category_failed=mark_listing_failed,
            category_resume_points=repository.category_resume_points(),
            on_category_progress=save_progress,
            count_pages_first=count_pages_first,
            on_incomplete_page=lambda name, page, num_pages, num_products: (
                incomplete_pages.append(
                    f"category {name}, page {page}/{num_pages}: "
                    f"got {num_products} products"
                )
            ),
        )
    except triangle.InvalidCategorySelectorError as e:
        utils.fail(str(e))

    with utils.database_write(repository):
        summary.category_sync = repository.sync_categories(inventory.iter_categories())

    # Products that could not be added, by code: a product can be listed in
    # several categories.
    failures: dict[str, str] = {}
    # Products whose SKUs were looked for, a product being listed in several
    # categories.
    sku_checked_codes: set[str] = set()
    abort_reason: str | None = None
    limit_reason: str | None = None

    # Print the summary even if interrupted.
    outcome = "failed"
    try:
        with progress:
            for index, product in enumerate(inventory, start=1):
                summary.num_entries = index
                progress.on_product(index, product)
                with utils.database_write(repository):
                    entry = _add_product(repository, product, failures, summary)

                if (
                    sku_scraper is not None
                    and entry is not None
                    and entry.code not in sku_checked_codes
                    and repository.needs_sku_scrape(entry, skus_older_than)
                ):
                    sku_checked_codes.add(entry.code)
                    progress.on_skus(entry.code, entry.name)
                    sku_scraper.scrape(entry)
        outcome = "completed"
    except triangle.ScrapeAbortedException as e:
        outcome = "stopped"
        abort_reason = _describe_abort(e)
    except fetch.BudgetExhaustedError as e:
        outcome = _LIMITED_OUTCOME
        limit_reason = str(e)
    except KeyboardInterrupt:
        outcome = "interrupted"
        raise
    finally:
        _print_problems(f"{len(incomplete_pages)} incomplete page(s)", incomplete_pages)
        _print_problems(
            f"Failed to add {len(failures)} product(s)", list(failures.values())
        )
        if sku_scraper is not None:
            sku_scraper.print_problems()

        _print_summary(repository, summary, outcome)

    _print_limit(limit_reason)
    if abort_reason is not None:
        utils.fail(abort_reason)


def _print_limit(reason: str | None):
    """Say which limit stopped the scrape, if one did."""
    if reason is not None:
        run_log.echo(f"\n{reason}.")


def _print_summary(
    repository: storage.ProductRepository,
    summary: (
        scrape_summary.ProductsSummary
        | scrape_summary.SkusSummary
        | scrape_summary.PricesSummary
    ),
    outcome: str,
):
    try:
        counts = repository.counts()
    except sqlalchemy.exc.SQLAlchemyError as e:
        # The error which ended the scrape can leave the database unusable.
        logger.warning(f"Failed to count the database entries: {e}")
        counts = None

    run_log.echo()
    for line in summary.format(outcome, counts):
        run_log.echo(line)


def _add_product(
    repository: storage.ProductRepository,
    product: triangle.Product,
    failures: dict[str, str],
    summary: scrape_summary.ProductsSummary,
) -> storage._StorageProduct | None:
    """Add a product found when listing a category, as well as its SKU and price
    if known.  Record in `failures` if it can't be added, and return None."""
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
        logger.warning(f"Failed to add product: {message}")
        failures[product.code] = message
        summary.add_failure(product)
        return None

    summary.add_product(product, result)

    if product.category_id is not None:
        is_new = repository.add_product_category(result.product, product.category_id)
        summary.add_product_category(product.code, product.category_id, is_new)

    if product.sku is None:
        return result.product

    sku_result = repository.add_sku(
        result.product, product.sku.code, product.sku.formatted_code
    )
    summary.add_sku(product.sku.code, sku_result)

    if product.price is not None:
        price_result = repository.add_product_price_sample(
            product.sku.code,
            product.price,
            product.in_promo,
            discard_equal=False,
        )
        summary.add_price(product, price_result)

    return result.product


def _print_problems(title: str, problems: list[str]):
    """Print the list of the problems of a kind, if there are any."""
    if not problems:
        return

    run_log.echo(f"\n{title}:")
    for problem in problems:
        run_log.echo(f"  {problem}")


def _describe_abort(error: triangle.ScrapeAbortedException) -> str:
    """Return the error message for a scrape stopped because of `error`."""
    message = f"{error}."
    if isinstance(error, triangle.AccessDeniedException):
        message += (
            '  If using the curl fetch backend, try "ct --fetch-backend chromium".'
        )

    return message


def _known_product_codes(
    repository: storage.ProductRepository, codes: list[str]
) -> list[str]:
    """Return `codes`, product codes which must all be in the database."""
    try:
        known = {product.code for product in repository.products(codes=codes)}
    except ValueError as e:
        utils.fail(str(e))

    _check_known("product", codes, known)
    return codes


def _known_sku_codes(
    repository: storage.ProductRepository, codes: list[str]
) -> list[str]:
    """Return `codes`, SKU codes which must all be in the database."""
    known = {sku.code for sku in repository.selected_skus(codes, [])}
    _check_known("SKU", codes, known)
    return codes


def _check_known(kind: str, codes: list[str], known: set[str]):
    unknown = [code for code in codes if code not in known]
    if unknown:
        utils.fail(f"No {kind} in the database with code {', '.join(unknown)}")


class _SkuScraper:
    """Fetches the SKUs of products and records them."""

    def __init__(
        self,
        repository: storage.ProductRepository,
        fetcher: fetch.Fetcher,
        summary: scrape_summary.SkusSummary,
    ):
        self._repository = repository
        self._fetcher = fetcher
        self._summary = summary
        # Products which no longer exist, and those whose SKUs couldn't be got.
        self.missing: list[str] = []
        self.failures: list[str] = []

    def scrape(self, product: storage._StorageProduct):
        """Fetch and record the SKUs of `product`.

        Raise ScrapeAbortedException or BudgetExhaustedError if the scrape can't
        go on."""
        summary = self._summary
        inventory = triangle.SkusInventory(
            self._fetcher, product.code, summary.requests
        )
        try:
            skus = list(inventory)
            logger.debug(f"Product {product.code} has the SKUs {skus}")
            with utils.database_write(self._repository):
                for sku in skus:
                    result = self._repository.add_sku(
                        product, sku.code, sku.formatted_code
                    )
                    summary.add_sku(sku.code, result)

                self._repository.mark_skus_checked(product)

            if skus:
                summary.num_with_skus += 1
            else:
                summary.num_without_skus += 1
        except triangle.NoSuchProductException:
            with utils.database_write(self._repository):
                self._repository.mark_skus_checked(product)

            logger.debug(f"Product {product.code} no longer exists")
            summary.num_missing_products += 1
            self.missing.append(f"{product.code} {product.name}")
        except triangle.UnknownProductErrorException as e:
            with utils.database_write(self._repository):
                self._repository.mark_skus_check_failed(product)

            logger.warning(f"Failed to get the SKUs of {product.code}: {e}")
            summary.num_failed_products += 1
            self.failures.append(f"{product.code} {product.name}: {e}")

    def print_problems(self):
        _print_problems(
            f"{len(self.missing)} product(s) no longer existing", self.missing
        )
        _print_problems(
            f"Failed to get the SKUs of {len(self.failures)} product(s)",
            self.failures,
        )


@cli.command(name="skus", cls=run_log.LoggedCommand, short_help="fetch product SKUs")
def scrape_skus(
    context: typer.Context,
    products: Annotated[list[str] | None, typer.Argument(metavar="PRODUCTS")] = None,
    db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH,
    older_than: Annotated[
        int,
        typer.Option(
            min=0,
            metavar="DAYS",
            help="Skip products whose SKUs were checked in the last DAYS calendar "
            "days, today included (0: skip none)",
        ),
    ] = 7,
    max_requests: _MaxRequestsOption = 0,
    max_duration: _MaxDurationOption = 0,
):
    """
    Fetch product SKUs.

    "ct scrape products" already does it for the products it lists.  Use this
    command for the others, or for specific products.

    The SKUs of all the products are fetched, unless restricted to those whose
    codes are given as PRODUCTS (e.g. 1234567P).

    Single-SKU products whose SKU is already known are skipped, as well as
    products checked recently (see --older-than), except if given as PRODUCTS.
    Those never attempted come first, then those attempted the longest ago.

    On a terminal, a progress bar is shown.  Use "ct -d" to also see the products
    processed.

    A summary is shown at the end, even if the scrape is interrupted.  The scrape
    stops if the retailer keeps refusing the requests, or if the format of its
    responses seems to have changed.
    """
    utils.start_run_log(context, db_path, "skus")
    utils.lock_database(context, db_path)
    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(
        context, db_path
    )

    num_skipped = 0
    if not products:
        products_query = repository.products_needing_sku_scrape(older_than)
        count = products_query.count()
        num_skipped = repository.products_needing_sku_scrape().count() - count
    else:
        products_query = repository.oldest_attempted_first(
            repository.products(codes=_known_product_codes(repository, products))
        )
        count = products_query.count()

    fetcher = utils.get_fetcher(context, max_requests, max_duration)
    summary = scrape_summary.SkusSummary(
        num_products=count,
        num_skipped=num_skipped,
        counts_before=repository.counts(),
    )
    progress = scrape_progress.SkusProgress(count)
    sku_scraper = _SkuScraper(repository, fetcher, summary)
    abort_reason: str | None = None
    limit_reason: str | None = None

    # Print the summary even if interrupted.
    outcome = "failed"
    try:
        with progress:
            for index, product in enumerate(products_query, start=1):
                progress.on_product(index, product.code, product.name)
                sku_scraper.scrape(product)
                progress.on_product_done()
        outcome = "completed"
    except triangle.ScrapeAbortedException as e:
        outcome = "stopped"
        abort_reason = _describe_abort(e)
    except fetch.BudgetExhaustedError as e:
        outcome = _LIMITED_OUTCOME
        limit_reason = str(e)
    except KeyboardInterrupt:
        outcome = "interrupted"
        raise
    finally:
        sku_scraper.print_problems()
        _print_summary(repository, summary, outcome)

    _print_limit(limit_reason)
    if abort_reason is not None:
        utils.fail(abort_reason)


@cli.command(
    name="prices", cls=run_log.LoggedCommand, short_help="fetch current product prices"
)
def scrape_prices(
    context: typer.Context,
    codes: Annotated[list[str] | None, typer.Argument(metavar="CODES")] = None,
    db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH,
    older_than: Annotated[
        int,
        typer.Option(
            min=0,
            metavar="DAYS",
            help="Skip SKUs having a price, or checked, in the last DAYS calendar "
            "days, today included (0: skip none)",
        ),
    ] = 1,
    discard_equal: Annotated[
        bool,
        typer.Option(
            "--discard-equal",
            help="Discard the previous sample when it is not needed to record "
            "price changes (by default, all samples are kept)",
        ),
    ] = False,
    max_requests: _MaxRequestsOption = 0,
    max_duration: _MaxDurationOption = 0,
):
    """
    Fetch current product prices.

    The prices of all the SKUs are fetched, except of those checked recently (see
    --older-than).  If CODES are given, only the SKUs they select are processed,
    all of them.  Each is either a SKU code (e.g. 1234567), or a product code
    (e.g. 1234567P), which selects the SKUs of that product.

    Those never attempted come first, then those attempted the longest ago.

    A sample is recorded for each price obtained, even if it didn't change.  With
    --discard-equal, the previous sample is discarded when it is not needed to
    record the price changes, as "ct prune-samples" does later.

    On a terminal, a progress bar is shown.  Use "ct -d" to also see the prices
    obtained.

    A summary is shown at the end, even if the scrape is interrupted.  The scrape
    stops if the retailer keeps refusing the requests, or if the format of its
    responses seems to have changed.
    """
    utils.start_run_log(context, db_path, "prices")
    utils.lock_database(context, db_path)
    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(
        context, db_path
    )

    num_skipped = 0
    if not codes:
        query = repository.skus_needing_price_scrape(older_than)
        num_skipped = repository.skus.count() - query.count()
    else:
        # Only product codes end with a letter other than "B".
        is_product = [code.endswith(("P", "Q")) for code in codes]
        sku_codes = _known_sku_codes(
            repository, [c for c, p in zip(codes, is_product) if not p]
        )
        product_codes = _known_product_codes(
            repository, [c for c, p in zip(codes, is_product) if p]
        )
        for product in repository.products(codes=product_codes):
            if not product.skus:
                run_log.echo(
                    f'No known SKU for product {product.code}, see "ct scrape skus"'
                )

        query = repository.selected_skus(sku_codes, product_codes)

    count = query.count()
    summary = scrape_summary.PricesSummary(
        num_skus=count,
        num_skipped=num_skipped,
        counts_before=repository.counts(),
    )
    progress = scrape_progress.PricesProgress(count)
    failures: list[str] = []
    abort_reason: str | None = None
    limit_reason: str | None = None

    def mark_checked(codes: Sequence[str]):
        with utils.database_write(repository):
            repository.mark_prices_checked(codes)

        summary.num_checked += len(codes)

    def add_failure(codes: Sequence[str], reason: str):
        with utils.database_write(repository):
            repository.mark_price_checks_failed(codes)

        logger.warning(
            f"Failed to get the price of the SKUs {', '.join(codes)}: {reason}"
        )
        summary.num_failed += len(codes)
        failures.append(f"{reason}: {', '.join(codes)}")

    price_fetcher = triangle.PriceFetcher(
        utils.get_fetcher(context, max_requests, max_duration),
        map(lambda s: s.code, query),
        on_checked=mark_checked,
        on_failed=add_failure,
        on_batch_done=progress.on_batch_done,
        stats=summary.requests,
    )

    # Print the summary even if interrupted.
    outcome = "failed"
    try:
        with progress:
            for index, info in enumerate(price_fetcher, start=1):
                progress.on_price(index, info.code, info.price)
                # Some responses have null as the current price.
                if info.price is None:
                    continue

                with utils.database_write(repository):
                    result = repository.add_product_price_sample(
                        info.code, info.price, info.in_promo, discard_equal
                    )

                summary.add_price(info.price, info.in_promo, result)
        outcome = "completed"
    except triangle.ScrapeAbortedException as e:
        outcome = "stopped"
        abort_reason = _describe_abort(e)
    except fetch.BudgetExhaustedError as e:
        outcome = _LIMITED_OUTCOME
        limit_reason = str(e)
    except KeyboardInterrupt:
        outcome = "interrupted"
        raise
    finally:
        _print_problems(
            f"Failed to get the price of {summary.num_failed} SKU(s)", failures
        )
        _print_summary(repository, summary, outcome)

    _print_limit(limit_reason)
    if abort_reason is not None:
        utils.fail(abort_reason)
