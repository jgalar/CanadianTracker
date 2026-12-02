"""Statistics about the scrapes, and their display."""

from __future__ import annotations

import collections
import dataclasses
import decimal
import time

from canadiantracker import storage, triangle

# Names of the product properties that a scrape can update, in display order.
_PRODUCT_FIELDS = {
    "name": "name",
    "url": "URL",
    "is_in_clearance": "clearance status",
    "is_multi_sku": "multi-SKU status",
}


def _format_duration(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02}m {seconds:02}s"
    if minutes:
        return f"{minutes}m {seconds:02}s"
    return f"{seconds}s"


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1_000_000:
        return f"{num_bytes / 1000:.1f} kB"
    return f"{num_bytes / 1_000_000:.1f} MB"


@dataclasses.dataclass
class ProductsSummary:
    """Statistics about a scrape of the products.

    A product can be listed several times, typically in several categories.
    Unless stated otherwise, products and SKUs are counted once, according to
    what happened the first time they were listed."""

    listing: triangle.ListingStats = dataclasses.field(
        default_factory=triangle.ListingStats
    )
    # State of the database before the scrape.
    counts_before: storage.DatabaseCounts | None = None
    start_time: float = dataclasses.field(default_factory=time.monotonic)
    category_sync: storage.CategorySyncResult = dataclasses.field(
        default_factory=storage.CategorySyncResult
    )
    # What was done to fetch the SKUs of the products listed, if it was.
    skus_fetch: SkusSummary | None = None

    # Product code and category ID of the observed links between them.
    product_categories: set[tuple[str, str]] = dataclasses.field(default_factory=set)
    num_new_product_categories: int = 0

    # Products listed, including repeats.
    num_entries: int = 0
    num_repeats: int = 0
    product_codes: set[str] = dataclasses.field(default_factory=set)
    failed_codes: set[str] = dataclasses.field(default_factory=set)
    num_new_products: int = 0
    num_updated_products: int = 0
    num_unchanged_products: int = 0
    # Number of updates of each product property, including those from repeats.
    field_updates: collections.Counter[str] = dataclasses.field(
        default_factory=collections.Counter
    )
    num_single_sku_products: int = 0
    num_multi_sku_products: int = 0
    num_unknown_sku_products: int = 0
    num_clearance_products: int = 0
    num_single_sku_without_sku: int = 0

    sku_codes: set[str] = dataclasses.field(default_factory=set)
    num_new_skus: int = 0
    num_known_skus: int = 0
    # Including those from repeats.
    num_moved_skus: int = 0

    priced_sku_codes: set[str] = dataclasses.field(default_factory=set)
    num_first_prices: int = 0
    num_unchanged_prices: int = 0
    num_increased_prices: int = 0
    num_decreased_prices: int = 0
    num_on_sale: int = 0
    # Including those from repeats.
    num_samples_added: int = 0
    num_samples_discarded: int = 0

    def add_failure(self, product: triangle.Product):
        if product.code in self.failed_codes:
            self.num_repeats += 1

        self.failed_codes.add(product.code)

    def add_product(
        self, product: triangle.Product, result: storage.ProductAddResult
    ) -> None:
        self.field_updates.update(result.updated_fields)

        if product.code in self.product_codes:
            self.num_repeats += 1
            return

        self.product_codes.add(product.code)
        if result.is_new:
            self.num_new_products += 1
        elif result.updated_fields:
            self.num_updated_products += 1
        else:
            self.num_unchanged_products += 1

        if product.is_multi_sku is None:
            self.num_unknown_sku_products += 1
        elif product.is_multi_sku:
            self.num_multi_sku_products += 1
        else:
            self.num_single_sku_products += 1
            if product.sku is None:
                self.num_single_sku_without_sku += 1

        if product.is_in_clearance:
            self.num_clearance_products += 1

    def add_product_category(self, product_code: str, category_id: str, is_new: bool):
        # Only the first observation can find the link to be new.
        self.product_categories.add((product_code, category_id))
        if is_new:
            self.num_new_product_categories += 1

    def add_sku(self, code: str, result: storage.SkuAddResult):
        if result == storage.SkuAddResult.MOVED:
            self.num_moved_skus += 1

        if code in self.sku_codes:
            return

        self.sku_codes.add(code)
        if result == storage.SkuAddResult.NEW:
            self.num_new_skus += 1
        else:
            self.num_known_skus += 1

    def add_price(
        self, product: triangle.Product, result: storage.PriceSampleAddResult
    ):
        assert product.sku is not None
        assert product.price is not None

        if result.rejected:
            return

        self.num_samples_added += 1
        if result.discarded_previous:
            self.num_samples_discarded += 1

        if product.sku.code in self.priced_sku_codes:
            return

        self.priced_sku_codes.add(product.sku.code)
        if result.previous_price is None:
            self.num_first_prices += 1
        elif product.price > result.previous_price:
            self.num_increased_prices += 1
        elif product.price < result.previous_price:
            self.num_decreased_prices += 1
        else:
            self.num_unchanged_prices += 1

        if product.in_promo:
            self.num_on_sale += 1

    def format(
        self, outcome: str, counts_after: storage.DatabaseCounts | None
    ) -> list[str]:
        """Return the lines of the summary of a scrape which ended as described
        by `outcome`."""
        listing = self.listing
        duration = time.monotonic() - self.start_time
        num_products = len(self.product_codes)
        updates = ", ".join(
            f"{label}: {self.field_updates[field]}"
            for field, label in _PRODUCT_FIELDS.items()
        )

        lines = [
            f"Summary: scrape {outcome} after {_format_duration(duration)}",
            "",
            "Listing:",
            f"  Categories skipped as recently listed: "
            f"{listing.num_skipped_categories}",
            f"  Categories to list: {listing.num_categories}",
            f"    pages counted: {listing.num_categories_counted}",
            f"    resumed: {listing.num_resumed_categories}",
            f"    fully listed: {listing.num_categories_listed}",
            f"    without products: {listing.num_empty_categories}",
            f"    whose number of pages changed: {listing.num_resized_categories}",
            f"  Pages listed: {listing.num_pages_listed} of {listing.num_pages}",
            f"    incomplete: {listing.num_incomplete_pages}",
            f"  Requests: {listing.num_requests}",
            f"    failed: {listing.num_failed_requests}",
            f"    with an error status: {listing.num_error_responses}",
            f"    repeated for lack of products: {listing.num_repeated_requests}",
            f"  Data received: {_format_size(listing.num_bytes)}",
        ]
        if duration > 0:
            rate = 60 * listing.num_pages_listed / duration
            lines.append(f"  Pages listed per minute: {rate:.1f}")

        num_links = len(self.product_categories)
        sync = self.category_sync
        lines += [
            "",
            "Category tree:",
            f"  Added: {sync.num_added}",
            f"  Renamed: {sync.num_renamed}",
            f"  Moved: {sync.num_moved}",
            f"  Recorded but absent from the tree: {sync.num_absent}",
            "",
            "Product categories:",
            f"  Distinct links observed: {num_links}",
            f"    new: {self.num_new_product_categories}",
            f"    already known: {num_links - self.num_new_product_categories}",
            "",
            "Products:",
            f"  Entries listed: {self.num_entries}",
            f"    repeats: {self.num_repeats}",
            f"  Distinct products recorded: {num_products}",
            f"    new: {self.num_new_products}",
            f"    already known, updated: {self.num_updated_products}",
            f"    already known, unchanged: {self.num_unchanged_products}",
            f"  Updates by property: {updates}",
            f"  Single-SKU: {self.num_single_sku_products}",
            f"    without SKU information: {self.num_single_sku_without_sku}",
            f"  Multi-SKU: {self.num_multi_sku_products}",
            f"  Unknown number of SKUs: {self.num_unknown_sku_products}",
            f"  In clearance: {self.num_clearance_products}",
            f"  Failed to add: {len(self.failed_codes)}",
            "",
            "SKUs:",
            f"  Distinct SKUs recorded: {len(self.sku_codes)}",
            f"    new: {self.num_new_skus}",
            f"    already known: {self.num_known_skus}",
            f"  Moved to another product: {self.num_moved_skus}",
            f"  Without price: {len(self.sku_codes - self.priced_sku_codes)}",
            "",
            "Prices:",
            f"  Distinct SKUs priced: {len(self.priced_sku_codes)}",
            f"    first price: {self.num_first_prices}",
            f"    unchanged: {self.num_unchanged_prices}",
            f"    increased: {self.num_increased_prices}",
            f"    decreased: {self.num_decreased_prices}",
            f"    on sale: {self.num_on_sale}",
            f"  Samples added: {self.num_samples_added}",
            f"  Redundant samples discarded: {self.num_samples_discarded}",
        ]

        if self.skus_fetch is not None:
            lines += self._format_skus_fetch(self.skus_fetch)

        before = self.counts_before
        if before is not None and counts_after is not None:
            not_listed = counts_after.products - num_products
            lines += [
                "",
                "Database:",
                f"  Products: {counts_after.products} "
                f"({counts_after.products - before.products:+})",
                f"    not listed by this scrape: {not_listed}",
                f"  SKUs: {counts_after.skus} ({counts_after.skus - before.skus:+})",
                f"  Price samples: {counts_after.samples} "
                f"({counts_after.samples - before.samples:+})",
                f"  Categories: {counts_after.categories} "
                f"({counts_after.categories - before.categories:+})",
                f"  Product categories: {counts_after.product_categories} "
                f"({counts_after.product_categories - before.product_categories:+})",
            ]

        return lines

    def _format_skus_fetch(self, skus: SkusSummary) -> list[str]:
        requests = skus.requests
        return [
            "",
            "Products whose SKUs were fetched:",
            f"  Checked: {skus.num_processed}",
            f"    with SKUs: {skus.num_with_skus}",
            f"    without SKUs: {skus.num_without_skus}",
            f"    no longer existing: {skus.num_missing_products}",
            f"    failed: {skus.num_failed_products}",
            f"  Requests: {requests.num_requests}",
            f"    without response: {requests.num_failed_requests}",
            f"    with an error status: {requests.num_error_responses}",
            f"  Data received: {_format_size(requests.num_bytes)}",
            f"  Distinct SKUs recorded: {len(skus.sku_codes)}",
            f"    new: {skus.num_new_skus}",
            f"    already known: {skus.num_known_skus}",
            f"  Moved to another product: {skus.num_moved_skus}",
        ]


@dataclasses.dataclass
class SkusSummary:
    """Statistics about a scrape of the SKUs."""

    # Number of products to process.
    num_products: int
    # Number of products left out for having been checked recently.
    num_skipped: int = 0
    # State of the database before the scrape.
    counts_before: storage.DatabaseCounts | None = None
    start_time: float = dataclasses.field(default_factory=time.monotonic)
    requests: triangle.RequestStats = dataclasses.field(
        default_factory=triangle.RequestStats
    )

    num_with_skus: int = 0
    num_without_skus: int = 0
    num_missing_products: int = 0
    num_failed_products: int = 0

    @property
    def num_processed(self) -> int:
        return (
            self.num_with_skus
            + self.num_without_skus
            + self.num_missing_products
            + self.num_failed_products
        )

    sku_codes: set[str] = dataclasses.field(default_factory=set)
    num_new_skus: int = 0
    num_known_skus: int = 0
    num_moved_skus: int = 0

    def add_sku(self, code: str, result: storage.SkuAddResult):
        if result == storage.SkuAddResult.MOVED:
            self.num_moved_skus += 1

        # A SKU can be part of several products.
        if code in self.sku_codes:
            return

        self.sku_codes.add(code)
        if result == storage.SkuAddResult.NEW:
            self.num_new_skus += 1
        else:
            self.num_known_skus += 1

    def format(
        self, outcome: str, counts_after: storage.DatabaseCounts | None
    ) -> list[str]:
        """Return the lines of the summary of a scrape which ended as described
        by `outcome`."""
        requests = self.requests
        duration = time.monotonic() - self.start_time
        num_processed = self.num_processed

        lines = [
            f"Summary: scrape {outcome} after {_format_duration(duration)}",
            "",
            "Requests:",
            f"  Sent: {requests.num_requests}",
            f"    without response: {requests.num_failed_requests}",
            f"    with an error status: {requests.num_error_responses}",
            f"  Data received: {_format_size(requests.num_bytes)}",
            "",
            "Products:",
            f"  Skipped as recently checked: {self.num_skipped}",
            f"  Processed: {num_processed} of {self.num_products}",
            f"    with SKUs: {self.num_with_skus}",
            f"    without SKUs: {self.num_without_skus}",
            f"    no longer existing: {self.num_missing_products}",
            f"    failed: {self.num_failed_products}",
        ]
        if duration > 0:
            lines.append(f"  Processed per minute: {60 * num_processed / duration:.1f}")

        lines += [
            "",
            "SKUs:",
            f"  Distinct SKUs recorded: {len(self.sku_codes)}",
            f"    new: {self.num_new_skus}",
            f"    already known: {self.num_known_skus}",
            f"  Moved to another product: {self.num_moved_skus}",
        ]

        before = self.counts_before
        if before is not None and counts_after is not None:
            lines += [
                "",
                "Database:",
                f"  SKUs: {counts_after.skus} ({counts_after.skus - before.skus:+})",
            ]

        return lines


@dataclasses.dataclass
class PricesSummary:
    """Statistics about a scrape of the prices."""

    # Number of SKUs to process.
    num_skus: int
    # Number of SKUs left out for having been checked recently.
    num_skipped: int = 0
    # State of the database before the scrape.
    counts_before: storage.DatabaseCounts | None = None
    start_time: float = dataclasses.field(default_factory=time.monotonic)
    requests: triangle.RequestStats = dataclasses.field(
        default_factory=triangle.RequestStats
    )

    num_checked: int = 0
    num_failed: int = 0
    num_priced: int = 0
    num_first_prices: int = 0
    num_unchanged_prices: int = 0
    num_increased_prices: int = 0
    num_decreased_prices: int = 0
    num_on_sale: int = 0
    num_samples_discarded: int = 0

    def add_price(
        self,
        price: decimal.Decimal,
        in_promo: bool,
        result: storage.PriceSampleAddResult,
    ):
        if result.rejected:
            return

        self.num_priced += 1
        if result.discarded_previous:
            self.num_samples_discarded += 1

        if result.previous_price is None:
            self.num_first_prices += 1
        elif price > result.previous_price:
            self.num_increased_prices += 1
        elif price < result.previous_price:
            self.num_decreased_prices += 1
        else:
            self.num_unchanged_prices += 1

        if in_promo:
            self.num_on_sale += 1

    def format(
        self, outcome: str, counts_after: storage.DatabaseCounts | None
    ) -> list[str]:
        """Return the lines of the summary of a scrape which ended as described
        by `outcome`."""
        requests = self.requests
        duration = time.monotonic() - self.start_time
        num_processed = self.num_checked + self.num_failed
        # A scrape interrupted while recording the prices of a batch has priced
        # SKUs not yet counted as checked.
        num_without_price = max(self.num_checked - self.num_priced, 0)

        lines = [
            f"Summary: scrape {outcome} after {_format_duration(duration)}",
            "",
            "Requests:",
            f"  Sent: {requests.num_requests}",
            f"    without response: {requests.num_failed_requests}",
            f"    with an error status: {requests.num_error_responses}",
            f"  Data received: {_format_size(requests.num_bytes)}",
            "",
            "SKUs:",
            f"  Skipped as recently checked: {self.num_skipped}",
            f"  Processed: {num_processed} of {self.num_skus}",
            f"    without price: {num_without_price}",
            f"    failed: {self.num_failed}",
            "",
            "Prices:",
            f"  SKUs priced: {self.num_priced}",
            f"    first price: {self.num_first_prices}",
            f"    unchanged: {self.num_unchanged_prices}",
            f"    increased: {self.num_increased_prices}",
            f"    decreased: {self.num_decreased_prices}",
            f"    on sale: {self.num_on_sale}",
            f"  Samples added: {self.num_priced}",
            f"  Redundant samples discarded: {self.num_samples_discarded}",
        ]

        before = self.counts_before
        if before is not None and counts_after is not None:
            lines += [
                "",
                "Database:",
                f"  Price samples: {counts_after.samples} "
                f"({counts_after.samples - before.samples:+})",
            ]

        return lines
