from __future__ import annotations

import dataclasses
import datetime
import decimal
import logging
import re
import time
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from typing import Callable, Generator, Tuple

from canadiantracker import tjson
from canadiantracker.fetch import (
    BudgetExhaustedError,
    Fetcher,
    FetcherUnavailableError,
    Response,
)

logger = logging.getLogger(__name__)


class _ProductCategory:
    """A category in the store's product hierarchy."""

    def __init__(
        self,
        id: str,
        name: str,
        subcategories: list[_ProductCategory],
        url: str | None = None,
    ):
        self._id = id
        self._name = name
        self._url = url
        self._subcategories = subcategories
        self._parent = None

        for sub in self._subcategories:
            sub._parent = self

    @property
    def id(self) -> str:
        return self._id

    @property
    def name(self) -> str:
        return self._name

    @property
    def url(self) -> str | None:
        return self._url

    @property
    def parent_id(self) -> str | None:
        return self._parent.id if self._parent else None

    @property
    def full_name(self) -> str:
        if self._parent:
            return f"{self._parent.full_name} > {self.name}"
        else:
            return self.name

    @property
    def subcategories(self) -> list[_ProductCategory]:
        return self._subcategories

    def visit(self, callback: Callable[[_ProductCategory, int], None], level: int):
        callback(self, level)
        for sub in self.subcategories:
            sub.visit(callback, level + 1)

    def iter_preorder(
        self, level: int
    ) -> Generator[Tuple[_ProductCategory, int], None, None]:
        yield self, level
        for cat in self.subcategories:
            yield from cat.iter_preorder(level + 1)


class _ProductCategories:
    """Collection of product categories forming a tree structure."""

    def __init__(self, categories: list[_ProductCategory]):
        self._categories = categories

    def visit(self, callback: Callable[[_ProductCategory, int], None]):
        for sub in self._categories:
            sub.visit(callback, 1)

    def iter_preorder(self):
        """Iterate on the category tree, in pre-order."""
        for cat in self._categories:
            yield from cat.iter_preorder(1)

    @property
    def categories(self) -> Iterable[_ProductCategory]:
        return self._categories


# Base URL of the API, as used by the pages of the site.
_API_URL = "https://www.canadiantire.ca/api/v1"

_base_headers = {
    "accept": "application/json, text/plain, */*",
    "bannerid": "CTR",
    "basesiteid": "CTR",
    "browse-mode": "OFF",
    "dnt": "1",
    "ocp-apim-subscription-key": "c01ef3612328420c9f5cd9277e815a0e",
    "referer": "https://www.canadiantire.ca/",
    "service-client": "ctr/web",
    "service-version": "v1",
    "x-web-host": "www.canadiantire.ca",
}


# Number of products per page of a product listing.
_PRODUCTS_PER_PAGE = 48

# How many times to request a listing page lacking products, and the delay in
# seconds between those requests.
_INCOMPLETE_PAGE_TRIES = 5
_INCOMPLETE_PAGE_DELAY = 2


def request_categories(fetcher: Fetcher) -> Response:
    """Request the category tree."""
    return fetcher.get(
        f"{_API_URL}/category/api/v1/categories?lang=en_CA",
        headers=_base_headers,
    )


def request_category_products(
    fetcher: Fetcher, category_id: str, page_number: int = 1
) -> Response:
    """Request one page of the products of a category.

    The query names the level of the category in the category tree
    ("ast-id-level-N").  However, it was observed (2026-11-27, on categories of
    levels 1 and 3) that the level passed makes no difference on the products
    returned: asking for level 1, 3, 5 or even 9 gave the same result count,
    page count and first page of products.  Some other parts of the response
    do differ.  The parameter can't be omitted (status 400), so always pass
    level 1."""
    return fetcher.get(
        f"{_API_URL}/search/v2/search?store=64&lang=en_CA&x1=ast-id-level-1&q1={category_id}&experience=category;count={_PRODUCTS_PER_PAGE};page={page_number}",
        headers=_base_headers,
    )


def request_product_family(fetcher: Fetcher, product_code: str) -> Response:
    """Request the description of a product, including its SKUs."""
    return fetcher.get(
        f"{_API_URL}/product/api/v1/product/productFamily/{product_code}?baseStoreId=CTR&lang=en_CA&storeId=64",
        headers=_base_headers,
        timeout=10,
    )


def request_price_availability(fetcher: Fetcher, sku_codes: Sequence[str]) -> Response:
    """Request the price and availability of some SKUs (at most 100)."""
    url = (
        f"{_API_URL}/product/api/v2/product/sku/PriceAvailability?lang=en_CA&storeId=64"
    )
    headers = _base_headers.copy()
    headers["content-type"] = "application/json"

    body: dict[str, object] = {
        "skus": [
            {
                "code": sku_code,
                "lowStockThreshold": 0,
            }
            for sku_code in sku_codes
        ]
    }

    return fetcher.post(url, headers=headers, body=body, timeout=10)


class Product:
    """A product returned by the Triangle API."""

    def __init__(
        self,
        code: str,
        name: str,
        is_in_clearance: bool,
        url: str,
        is_multi_sku: bool | None = None,
        sku: Sku | None = None,
        price: decimal.Decimal | None = None,
        in_promo: bool = False,
        category_id: str | None = None,
    ):
        self._code = code
        self._name = name
        self._is_in_clearance = is_in_clearance
        self._url = url
        self._is_multi_sku = is_multi_sku
        self._sku = sku
        self._price = price
        self._in_promo = in_promo
        self._category_id = category_id

    @classmethod
    def from_search_result(
        cls, result: tjson.ObjVal, category_id: str | None = None
    ) -> Product:
        """Create a Product from an entry of a product search response, found by
        listing the category `category_id`."""
        multi_sku_val = result.opt_at("isMultiSku", tjson.BoolVal)
        is_multi_sku = None if multi_sku_val is None else multi_sku_val.val
        sku = None
        price = None

        # Search results describe the SKU and price of single-SKU products.
        if is_multi_sku is False:
            formatted_code_val = result.opt_at("skuId", tjson.StrVal)
            formatted_code = (
                "" if formatted_code_val is None else formatted_code_val.val
            )
            extra_info = result.opt_at("extraInfo", tjson.ArrayVal)

            # The last character is a digit, or "B" for balloon bouquets.
            if re.fullmatch(r"\d{3}-\d{4}-[\dB]", formatted_code) and extra_info:
                code = extra_info.at(0, tjson.ObjVal).at("skuId", tjson.StrVal)
                sku = Sku(code.val, formatted_code)
                current_price = result.opt_at("currentPrice", tjson.ObjVal)
                if current_price is not None:
                    value = current_price.opt_at("value", tjson.NumberVal)
                    if value is not None:
                        price = value.as_decimal

        badges = result.at("badges", tjson.ArrayVal).iter(tjson.StrVal)
        on_sale = result.opt_at("isOnSale", tjson.BoolVal)

        return cls(
            code=result.at("code", tjson.StrVal).val,
            name=result.at("title", tjson.StrVal).val,
            is_in_clearance=any(badge.val == "CLEARANCE" for badge in badges),
            url=result.at("url", tjson.StrVal).val,
            is_multi_sku=is_multi_sku,
            sku=sku,
            price=price,
            in_promo=on_sale is not None and on_sale.val,
            category_id=category_id,
        )

    @property
    def code(self) -> str:
        return self._code

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_in_clearance(self) -> bool:
        return self._is_in_clearance

    @property
    def url(self) -> str:
        return self._url

    @property
    def is_multi_sku(self) -> bool | None:
        return self._is_multi_sku

    @property
    def sku(self) -> Sku | None:
        """The only SKU of a single-SKU product, if known."""
        return self._sku

    @property
    def price(self) -> decimal.Decimal | None:
        """The price of `sku`, if known."""
        return self._price

    @property
    def in_promo(self) -> bool:
        return self._in_promo

    @property
    def category_id(self) -> str | None:
        """The category in whose listing the product was found, if any."""
        return self._category_id

    def __repr__(self):
        props = {
            "name": self.name,
            "code": self.code,
            "is_in_clearance": self._is_in_clearance,
        }
        return str(props)


class Sku:
    """A SKU returned by the Triangle API."""

    def __init__(self, code: str, formatted_code: str | None):
        self._code = code
        self._formatted_code = formatted_code

    @property
    def code(self) -> str:
        return self._code

    @property
    def formatted_code(self) -> str | None:
        """The code in its printed form, which the retailer doesn't always
        give."""
        return self._formatted_code

    def __repr__(self):
        props = {
            "code": self.code,
            "formatted_code": self.formatted_code,
        }
        return str(props)


class PriceInfo:
    """Price and availability info for a SKU returned by the Triangle API."""

    def __init__(self, result: tjson.ObjVal):
        self._result = result

    @property
    def price(self) -> decimal.Decimal | None:
        current_price = self._result.at("currentPrice", tjson.Val)
        if isinstance(current_price, tjson.NullVal):
            return None

        return (
            self._result.at("currentPrice", tjson.ObjVal)
            .at("value", tjson.NumberVal)
            .as_decimal
        )

    @property
    def code(self) -> str:
        return self._result.at("code", tjson.StrVal).val

    @property
    def in_promo(self) -> bool:
        on_sale = self._result.opt_at("isOnSale", tjson.BoolVal)
        return on_sale is not None and on_sale.val

    def __repr__(self) -> str:
        return str(self.__dict__)


class InvalidCategorySelectorError(ValueError):
    """Raised when a category selector doesn't select anything."""

    def __init__(self, selector: str, reason: str):
        super().__init__(selector, reason)
        self._selector = selector
        self._reason = reason

    def __str__(self) -> str:
        return f"Invalid category selector `{self._selector}`: {self._reason}"


def _select_categories(
    selector: str, top_categories: Iterable[_ProductCategory]
) -> list[_ProductCategory]:
    """Return the categories matching `selector`.

    A selector is a "/"-separated path.  It starts with a category ID, "*" (the
    top level categories) or "**" (all categories).  Each following element is
    "*" (the immediate subcategories) or "**" (the subcategories at any depth).

    Raise InvalidCategorySelectorError if nothing matches."""

    def descendants(categories: Iterable[_ProductCategory]) -> list[_ProductCategory]:
        return [cat for c in categories for cat, _ in c.iter_preorder(1)]

    first, *rest = selector.split("/")
    if first == "*":
        selected = list(top_categories)
    elif first == "**":
        selected = descendants(top_categories)
    else:
        selected = [c for c in descendants(top_categories) if c.id == first]
        if not selected:
            raise InvalidCategorySelectorError(selector, f"unknown category {first}")

    for element in rest:
        children = [sub for c in selected for sub in c.subcategories]
        if element == "*":
            selected = children
        elif element == "**":
            selected = descendants(children)
        else:
            raise InvalidCategorySelectorError(
                selector, f'expected "*" or "**" instead of `{element}`'
            )

    if not selected:
        raise InvalidCategorySelectorError(selector, "no category matches")

    return selected


@dataclasses.dataclass(frozen=True)
class PageProgress:
    """Position of a page of products in the scrape of an inventory.  Indices and
    page numbers start at 1."""

    category_name: str
    # Level of the category in the category tree.
    category_level: int
    category_index: int
    num_categories: int
    # Page within the category.
    page: int
    num_pages: int
    # Page within all the categories being scraped.
    total_page: int
    # Only counting the categories whose pages were counted so far.
    num_total_pages: int


@dataclasses.dataclass(frozen=True)
class ResumePoint:
    """Where to go on with the listing of a category."""

    # The first page left to list.
    page: int
    # Whether some earlier page was incomplete.
    incomplete: bool


@dataclasses.dataclass
class ListingStats:
    """Statistics about the listing of an inventory, updated as it progresses."""

    # Categories to list, those whose pages were counted, and those listed
    # entirely.
    num_categories: int = 0
    # Selected categories left out, being in `skipped_category_ids`.
    num_skipped_categories: int = 0
    # Categories whose listing went on from where it had stopped, among those
    # counted.
    num_resumed_categories: int = 0
    num_categories_counted: int = 0
    num_categories_listed: int = 0
    # Categories without products, and those whose number of pages changed while
    # scraping, among those listed entirely.
    num_empty_categories: int = 0
    num_resized_categories: int = 0
    # Pages to list, known once all categories are counted, and those listed.
    num_pages: int = 0
    num_pages_listed: int = 0
    num_incomplete_pages: int = 0
    # Requests sent, those which got no response, those which got a response
    # objecting to them, and those sent again because a page lacked products.
    num_requests: int = 0
    num_failed_requests: int = 0
    num_error_responses: int = 0
    num_repeated_requests: int = 0
    # Size of the bodies of the responses, encoded in UTF-8.
    num_bytes: int = 0


def _num_pages(listing: tjson.ObjVal) -> int:
    """Number of pages of a category, as given by a page of its listing."""
    return listing.at("pagination", tjson.ObjVal).at("total", tjson.IntVal).val


def _num_listing_requests(num_pages: int, max_pages: int) -> int:
    """Number of pages requested to list a category having `num_pages` pages,
    `max_pages` being a limit, or 0 for none."""
    if max_pages != 0:
        num_pages = min(num_pages, max_pages)

    # The first page is requested even if the category has no pages.
    return max(num_pages, 1)


class ProductInventory(Iterable):
    """Iterates over all products in the store's inventory via the Triangle API."""

    def __init__(
        self,
        fetcher: Fetcher,
        category_levels_to_scrape: list[int] | None,
        dev_max_categories: int = 0,
        dev_max_pages_per_category: int = 0,
        on_page: Callable[[PageProgress], None] | None = None,
        category_selectors: Sequence[str] | None = None,
        on_incomplete_page: Callable[[str, int, int, int], None] | None = None,
        on_page_count: Callable[[str, int, int, int], None] | None = None,
        on_categories: Callable[[list[tuple[str, int]]], None] | None = None,
        stats: ListingStats | None = None,
        skipped_category_ids: Collection[str] = (),
        on_category_listed: Callable[[str], None] | None = None,
        category_attempt_times: Mapping[str, datetime.datetime] | None = None,
        count_pages_first: bool = True,
        on_category_failed: Callable[[str], None] | None = None,
        category_resume_points: Mapping[str, ResumePoint] | None = None,
        on_category_progress: Callable[[str, ResumePoint], None] | None = None,
    ):
        """If `category_selectors` is given, scrape only the categories matching
        one of them (see _select_categories), and ignore
        `category_levels_to_scrape`.  Otherwise, scrape the categories of the
        given levels, or all of them if it is None.

        Raise InvalidCategorySelectorError if a selector matches nothing.

        Iterating first calls `on_categories` with the full name and level of
        each category to scrape, in the order they get scraped.

        It then gets the number of pages of each category to
        scrape, from its first page, before listing any of them.  If
        `count_pages_first` is False, it instead does so for each category right
        before listing it.  `on_page_count` is called for each of them,
        with the full name of the category, its number of pages, its index and the
        number of categories.  These first pages are kept, and not requested again
        when the products are listed.

        `on_page` is called for each page of products received, before its
        products are yielded.  The numbers of pages it receives are adjusted if
        later pages show that the number of pages of a category changed.

        A page other than the last one having fewer products than expected is
        requested again.  If that doesn't help, `on_incomplete_page` is called
        with the full name of the category, the page number, the number of pages
        and the number of products obtained.

        The categories whose ID is in `skipped_category_ids` are not scraped, even
        if selected.

        `on_category_listed` is called with the ID of a category once all its
        products have been yielded, if none of its pages was left out or
        incomplete.

        The categories are scraped in the order of the category tree.  If
        `category_attempt_times` is given, holding when listing categories was
        last attempted by ID, scrape those absent from it first, then those
        attempted the longest ago.

        `on_category_failed` is called with the ID of a category once all its
        pages to list were, if some were incomplete.

        `on_category_progress` is called after the products of a page have been
        yielded, if the category has more pages, with its ID and where to resume
        its listing.  Pass this as `category_resume_points`, by category ID, to
        go on from there: these categories are scraped before the others, from
        that page, unless they no longer have it.  Neither is used if
        `dev_max_pages_per_category` is not 0.

        If `stats` is given, keep it up to date."""
        self._stats = stats if stats is not None else ListingStats()
        self._fetcher = fetcher
        self._on_page = on_page
        self._on_incomplete_page = on_incomplete_page
        self._on_page_count = on_page_count
        self._on_categories = on_categories
        self._dev_max_pages_per_category = dev_max_pages_per_category
        self._dev_max_categories = dev_max_categories
        self._skipped_category_ids = skipped_category_ids
        self._on_category_listed = on_category_listed
        self._category_attempt_times = category_attempt_times or {}
        self._on_category_failed = on_category_failed
        self._resume_points: Mapping[str, ResumePoint] = {}
        self._on_category_progress = None
        if dev_max_pages_per_category == 0:
            self._resume_points = category_resume_points or {}
            self._on_category_progress = on_category_progress
        self._count_pages_first = count_pages_first
        # The Triangle product listing API seems to have an internal limit
        # that prevents listing more than ~10,000 items. To work around this,
        # we list products by category.
        #
        # Categories are hierarchical, for example: automotive,
        # automotive::car-cleaning. Overall, most products seem to belong to
        # a sub-category and to the higher-level categories that contain that
        # category.
        #
        # However, we have seen illogical results, where scraping, say, all level 2
        # categories under automotive, we found more products than by just scraping
        # automotive.  There is therefore some value in scraping all categories, at
        # all levels.  But this is very expensive (there are 5 levels of categories
        # at the time of writing), so the caller chooses which levels to scrape.
        self._categories = self._fetch_categories()
        for cat, level in self._categories.iter_preorder():
            logger.debug(f"[{level}] {cat.id} - {cat.full_name}")

        # The search API returns unrelated products for an unknown category, so
        # the selectors are checked against the category tree.
        self._category_ids = None
        if category_selectors is not None:
            self._category_ids = {
                cat.id
                for selector in category_selectors
                for cat in _select_categories(selector, self._categories.categories)
            }

        self._category_levels_to_scrape = category_levels_to_scrape
        logger.debug(f"Category levels to scrape: {self._category_levels_to_scrape}")

    def _fetch_categories(self) -> _ProductCategories:
        """Fetch the list of categories, create some objects out of it."""
        self._stats.num_requests += 1
        response = request_categories(self._fetcher)
        self._stats.num_bytes += len(response.text.encode())

        if response.status_code != 200:
            logger.error(response.text)
            raise RuntimeError("Failed to get category list")

        def _handle_categories(raw: tjson.ArrayVal) -> list[_ProductCategory]:
            def _handle_one_category(raw: tjson.ObjVal) -> _ProductCategory:
                subcats = _handle_categories(raw.at("subcategories", tjson.ArrayVal))
                url = raw.opt_at("url", tjson.StrVal)
                return _ProductCategory(
                    raw.at("id", tjson.StrVal).val,
                    raw.at("name", tjson.StrVal).val,
                    subcats,
                    None if url is None else url.val,
                )

            cats = []
            for c in raw.iter(tjson.ObjVal):
                cats.append(_handle_one_category(c))
            cats.sort(key=lambda category: category.name)
            return cats

        categories = _handle_categories(
            response.json().at("categories", tjson.ArrayVal)
        )
        return _ProductCategories(categories)

    def iter_categories(self) -> Iterator[_ProductCategory]:
        """Iterate on all the categories of the tree, selected or not, parents
        coming before their subcategories."""
        for category, _ in self._categories.iter_preorder():
            yield category

    def _is_selected(self, category: _ProductCategory, level: int) -> bool:
        if self._category_ids is not None:
            return category.id in self._category_ids

        return (
            self._category_levels_to_scrape is None
            or level in self._category_levels_to_scrape
        )

    def _request_page(self, category: _ProductCategory, page: int) -> Response:
        """Request a page of the listing of a category until a response is
        received which doesn't object to the requests."""
        while True:
            self._stats.num_requests += 1
            try:
                response = request_category_products(
                    self._fetcher, category.id, page_number=page
                )
            except FetcherUnavailableError:
                raise
            except Exception as e:
                self._stats.num_failed_requests += 1
                logger.warning(
                    f"Request of page {page} of category {category.full_name} failed with exception: {e}"
                )
                continue

            self._stats.num_bytes += len(response.text.encode())

            # The fetcher takes care of waiting before the next request.
            if response.is_objection:
                self._stats.num_error_responses += 1
                logger.warning(
                    f"Request of page {page} of category {category.full_name} got status code {response.status_code}"
                )
                continue

            return response

    def _first_page(self, category: _ProductCategory) -> tuple[Response, ResumePoint]:
        """Request the page from which to list `category`.  Return it, and the
        point it corresponds to."""
        point = self._resume_points.get(category.id)
        if point is not None:
            # Don't trust an empty page to tell that the category shrank.
            for ntry in range(1, _INCOMPLETE_PAGE_TRIES + 1):
                if ntry > 1:
                    time.sleep(_INCOMPLETE_PAGE_DELAY)
                    self._stats.num_repeated_requests += 1

                response = self._request_page(category, point.page)
                listing = response.json()
                if len(listing.at("products", tjson.ArrayVal)) > 0:
                    break

            if _num_pages(listing) >= point.page:
                self._stats.num_resumed_categories += 1
                return response, point

            logger.info(
                f"Category {category.full_name} no longer has page {point.page}, listing it from the start"
            )

        return self._request_page(category, 1), ResumePoint(1, False)

    def __iter__(self) -> Iterator[Product]:
        categories = [
            (cat, level)
            for cat, level in self._categories.iter_preorder()
            if self._is_selected(cat, level)
        ]
        num_selected = len(categories)
        categories = [
            (cat, level)
            for cat, level in categories
            if cat.id not in self._skipped_category_ids
        ]
        self._stats.num_skipped_categories = num_selected - len(categories)
        # The sort is stable: the tree order remains among equals.
        categories.sort(
            key=lambda c: (
                c[0].id not in self._resume_points,
                self._category_attempt_times.get(c[0].id, datetime.datetime.min),
            )
        )
        if self._dev_max_categories != 0:
            categories = categories[: self._dev_max_categories]

        if self._on_categories is not None:
            self._on_categories([(cat.full_name, level) for cat, level in categories])

        self._stats.num_categories = len(categories)

        def num_requests_left(num_pages: int, start: ResumePoint) -> int:
            requests = _num_listing_requests(
                num_pages, self._dev_max_pages_per_category
            )
            return requests - (start.page - 1)

        def count_pages(index: int) -> tuple[Response, int, ResumePoint]:
            """Return the first page to list of the category of the given index,
            from 1, its number of pages, and where its listing starts."""
            category = categories[index - 1][0]
            response, start = self._first_page(category)
            num_pages = _num_pages(response.json())
            self._stats.num_categories_counted += 1

            if self._on_page_count is not None:
                self._on_page_count(
                    category.full_name, num_pages, index, len(categories)
                )

            return response, num_pages, start

        # The first page to list of each category, its number of pages and where
        # its listing starts, if counted before listing.
        first_pages: list[tuple[Response | None, int, ResumePoint]] = []
        if self._count_pages_first:
            first_pages += map(count_pages, range(1, len(categories) + 1))

        num_total_pages = sum(
            num_requests_left(num_pages, start) for _, num_pages, start in first_pages
        )
        total_page = 0
        self._stats.num_pages = num_total_pages

        for index, (cat, level) in enumerate(categories, start=1):
            if self._count_pages_first:
                first_page, num_pages, start = first_pages[index - 1]
                # Free the memory as the categories get listed.
                first_pages[index - 1] = (None, num_pages, start)
            else:
                first_page, num_pages, start = count_pages(index)
                num_total_pages += num_requests_left(num_pages, start)
                self._stats.num_pages = num_total_pages

            counted_num_pages = num_pages
            num_category_products = 0
            page = start.page
            complete = not start.incomplete
            has_incomplete_page = start.incomplete

            # Attempts at getting the current page, and the most complete
            # response among them.
            tries = 0
            best_response = None

            # The first page is processed even if the category has no pages.
            while page == start.page or page <= num_pages:
                if first_page is not None:
                    response = first_page
                    first_page = None
                else:
                    logger.debug(
                        f"Fetching listing of category {cat.full_name} (page {page}/{num_pages})"
                    )
                    response = self._request_page(cat, page)

                listing = response.json()
                products = listing.at("products", tjson.ArrayVal)

                # The API was observed to occasionally return an empty page in
                # the middle of a listing, and the full page when asked again.
                tries += 1
                if best_response is None or len(products) > len(
                    best_response.at("products", tjson.ArrayVal)
                ):
                    best_response = listing

                num_products = len(best_response.at("products", tjson.ArrayVal))
                # The number of pages can change while scraping.  An empty page is
                # not trusted to tell.
                if num_products > 0:
                    new_num_pages = _num_pages(best_response)
                    num_total_pages += _num_listing_requests(
                        new_num_pages, self._dev_max_pages_per_category
                    ) - _num_listing_requests(
                        num_pages, self._dev_max_pages_per_category
                    )
                    num_pages = new_num_pages
                    self._stats.num_pages = num_total_pages

                if page < num_pages and num_products < _PRODUCTS_PER_PAGE:
                    logger.warning(
                        f"Page {page}/{num_pages} of category {cat.full_name} has {len(products)} products instead of {_PRODUCTS_PER_PAGE} (try {tries}/{_INCOMPLETE_PAGE_TRIES})"
                    )
                    if tries < _INCOMPLETE_PAGE_TRIES:
                        time.sleep(_INCOMPLETE_PAGE_DELAY)
                        self._stats.num_repeated_requests += 1
                        continue

                    self._stats.num_incomplete_pages += 1
                    complete = False
                    has_incomplete_page = True
                    if self._on_incomplete_page is not None:
                        self._on_incomplete_page(
                            cat.full_name, page, num_pages, num_products
                        )

                listing = best_response
                tries = 0
                best_response = None

                total_page += 1
                self._stats.num_pages_listed = total_page
                num_category_products += num_products
                if self._on_page is not None:
                    self._on_page(
                        PageProgress(
                            category_name=cat.full_name,
                            category_level=level,
                            category_index=index,
                            num_categories=len(categories),
                            page=page,
                            num_pages=num_pages,
                            total_page=total_page,
                            num_total_pages=num_total_pages,
                        )
                    )

                for product in listing.at("products", tjson.ArrayVal).iter(
                    tjson.ObjVal
                ):
                    assert product.at("type", tjson.StrVal).val == "PRODUCT"

                    yield Product.from_search_result(product, cat.id)

                if page < num_pages and self._on_category_progress is not None:
                    self._on_category_progress(
                        cat.id, ResumePoint(page + 1, has_incomplete_page)
                    )

                if (
                    self._dev_max_pages_per_category != 0
                    and self._dev_max_pages_per_category == page
                ):
                    complete = complete and page >= num_pages
                    break

                page = page + 1

            self._stats.num_categories_listed += 1
            if start.page == 1 and num_category_products == 0:
                self._stats.num_empty_categories += 1
            if num_pages != counted_num_pages:
                self._stats.num_resized_categories += 1

            if complete and self._on_category_listed is not None:
                self._on_category_listed(cat.id)

            if has_incomplete_page and self._on_category_failed is not None:
                self._on_category_failed(cat.id)


class NoSuchProductException(RuntimeError):
    """Raised when a product does not exist in the Triangle API."""

    pass


class UnknownProductErrorException(RuntimeError):
    """Raised when a product can't be fetched, with the reason as message."""

    pass


class RequestFailedException(RuntimeError):
    """Raised when a request doesn't get an answer after a few tries, with the
    reason as message."""

    pass


class UnexpectedResponseException(UnknownProductErrorException):
    """Raised when the response about a product doesn't have the expected
    format."""

    pass


class ScrapeAbortedException(RuntimeError):
    """Raised when going on with a scrape is pointless."""

    pass


class AccessDeniedException(ScrapeAbortedException):
    """Raised when the retailer keeps refusing requests."""

    pass


class UnexpectedFormatException(ScrapeAbortedException):
    """Raised when the responses keep having an unexpected format."""

    pass


# Characters logged of the body of a response which can't be understood.
_MAX_LOGGED_BODY = 10_000

# Attempts at getting an answer to a request, and delay between them.
_REQUEST_TRIES = 5
_RETRY_DELAY = 5
# Number of requests refused in a row (HTTP 403) after which to give up.
_MAX_CONSECUTIVE_REFUSALS = 10
# Number of unexpected responses in a row after which to give up, the format
# having likely changed.
_MAX_CONSECUTIVE_UNEXPECTED = 10


@dataclasses.dataclass
class RequestStats:
    """Statistics about the requests of a scrape."""

    num_requests: int = 0
    # Requests which got no response, and those which got an error status.
    num_failed_requests: int = 0
    num_error_responses: int = 0
    # Latest responses in a row refusing the request.
    num_consecutive_refusals: int = 0
    # Latest responses in a row having an unexpected format.
    num_consecutive_unexpected: int = 0
    # Size of the bodies of the responses, encoded in UTF-8.
    num_bytes: int = 0


def _error_message(error: Exception) -> str:
    # str() of a KeyError quotes its message.
    return str(error.args[0] if isinstance(error, KeyError) else error)


def _request_with_retries(
    send: Callable[[], Response],
    description: str,
    stats: RequestStats,
    is_answer: Callable[[Response], bool],
) -> Response:
    """Send a request until getting a response for which `is_answer` returns True,
    a few times at most.

    `description` names the request in the logs.  Raise RequestFailedException if
    no try succeeds, and AccessDeniedException if too many requests in a row were
    refused."""
    reason = ""
    for ntry in range(1, _REQUEST_TRIES + 1):
        if ntry > 1:
            time.sleep(_RETRY_DELAY)

        stats.num_requests += 1
        try:
            response = send()
        except FetcherUnavailableError:
            raise
        except Exception as e:
            stats.num_failed_requests += 1
            reason = str(e)
            logger.warning(
                f"{description} failed with exception "
                f"(try {ntry}/{_REQUEST_TRIES}): {e}"
            )
            continue

        stats.num_bytes += len(response.text.encode())

        if response.status_code == 403:
            stats.num_consecutive_refusals += 1
        else:
            stats.num_consecutive_refusals = 0

        if is_answer(response):
            return response

        stats.num_error_responses += 1
        reason = f"got status code {response.status_code}"
        logger.warning(f"{description}: {reason} (try {ntry}/{_REQUEST_TRIES})")
        logger.debug(response.text)

        if stats.num_consecutive_refusals >= _MAX_CONSECUTIVE_REFUSALS:
            raise AccessDeniedException(
                f"{stats.num_consecutive_refusals} requests in a row were refused "
                "(HTTP 403)"
            )

    raise RequestFailedException(reason)


# Statuses of the responses about a product which doesn't exist.  Unknown codes
# were observed to get 410.
_NO_SUCH_PRODUCT_STATUSES = (404, 410)


class SkusInventory(Iterable):
    """Fetches all SKUs for a given product from the Triangle API."""

    def __init__(
        self, fetcher: Fetcher, product_code: str, stats: RequestStats | None = None
    ):
        """If `stats` is given, keep it up to date.  Share it between the
        products of a scrape, to notice when all of them fail the same way."""
        self._fetcher = fetcher
        self._product_code = product_code
        self._stats = stats if stats is not None else RequestStats()

    def __iter__(self) -> Iterator[Sku]:
        """Raise NoSuchProductException if the product doesn't exist,
        UnknownProductErrorException if it can't be fetched after a few tries
        (UnexpectedResponseException if the response can't be understood), and
        ScrapeAbortedException if too many requests or products in a row failed
        in a way suggesting that all will."""
        response = self._request()

        try:
            # Get them all before yielding any, to not return only some.
            skus = self._parse(response)
        except (KeyError, TypeError, ValueError) as e:
            self._stats.num_consecutive_unexpected += 1
            reason = f"unexpected response format ({_error_message(e)})"
            logger.warning(f"Product {self._product_code}: {reason}")
            logger.debug(response.text[:_MAX_LOGGED_BODY])

            if self._stats.num_consecutive_unexpected >= _MAX_CONSECUTIVE_UNEXPECTED:
                raise UnexpectedFormatException(
                    f"{self._stats.num_consecutive_unexpected} products in a row had "
                    f"a response with an unexpected format, the latest: {_error_message(e)}"
                ) from e

            raise UnexpectedResponseException(reason) from e

        self._stats.num_consecutive_unexpected = 0
        yield from skus

    @staticmethod
    def _parse(response: Response) -> list[Sku]:
        """Return the SKUs given by the description of a product."""
        # Some stale products didn't have a skus list in the response.  The
        # CT website was broken for those, so we just ignore them.
        skus = response.json().opt_at("skus", tjson.ArrayVal)
        if skus is None:
            return []

        result: list[Sku] = []
        for sku in skus.iter(tjson.ObjVal):
            formatted_code = sku.opt_at("formattedCode", tjson.StrVal)
            result.append(
                Sku(
                    sku.at("code", tjson.StrVal).val,
                    None if formatted_code is None else formatted_code.val,
                )
            )

        return result

    def _request(self) -> Response:
        """Request the description of the product."""
        try:
            response = _request_with_retries(
                lambda: request_product_family(self._fetcher, self._product_code),
                f"Request of product {self._product_code}",
                self._stats,
                lambda r: r.status_code in (200, 206, *_NO_SUCH_PRODUCT_STATUSES),
            )
        except RequestFailedException as e:
            raise UnknownProductErrorException(str(e)) from e

        if response.status_code in _NO_SUCH_PRODUCT_STATUSES:
            raise NoSuchProductException

        return response


# Why the price of a SKU couldn't be obtained when all those asked about so far
# were refused.
_NO_COMPANION_REASON = "refused when asked first, with no SKU to ask first"

# Error message of a price query in which no SKU is known to the retailer.
_NO_KNOWN_SKU_ERROR = "Atleast one of SKU/Product must be included"


def _is_price_answer(response: Response) -> bool:
    return response.status_code in (200, 400) or (
        response.status_code == 404 and _NO_KNOWN_SKU_ERROR in response.text
    )


class PriceFetcher(Iterable):
    """Fetches price info for SKUs in batches from the Triangle API."""

    # The API answers about the first 100 SKUs of a request, ignoring the others
    # without an error (observed 2026-12-01): never ask about more.
    _BATCH_SIZE = 100

    def __init__(
        self,
        fetcher: Fetcher,
        sku_codes: Iterator[str],
        on_checked: Callable[[Sequence[str]], None] | None = None,
        on_failed: Callable[[Sequence[str], str], None] | None = None,
        on_batch_done: Callable[[int], None] | None = None,
        stats: RequestStats | None = None,
    ):
        """Iterating gives what the retailer says about the SKUs `sku_codes`.  It
        doesn't say anything about some of them.

        After yielding what was obtained about a batch of SKUs, call `on_checked`
        with the codes of those about which the retailer answered, `on_failed`
        with the codes of those whose price couldn't be obtained and the reason,
        and `on_batch_done` with the number of SKUs of the batch.

        If `stats` is given, keep it up to date.

        Iterating raises ScrapeAbortedException if too many requests in a row
        failed in a way suggesting that all will.  If the fetcher raises
        BudgetExhaustedError, what was obtained so far is given before letting it
        through."""
        self._fetcher = fetcher
        self._sku_codes = sku_codes
        self._on_checked = on_checked
        self._on_failed = on_failed
        self._on_batch_done = on_batch_done
        self._stats = stats if stats is not None else RequestStats()
        # A SKU which was answered about when asked first in a request.
        self._companion: str | None = None

    @staticmethod
    def _batches(it: Iterator, batch_max_size: int) -> Generator[list, None, None]:
        batch = []
        for element in it:
            batch.append(element)
            if len(batch) == batch_max_size:
                yield batch
                batch = []

        if len(batch) > 0:
            yield batch

    def __iter__(self) -> Iterator[PriceInfo]:
        for batch in self._batches(self._sku_codes, self._BATCH_SIZE):
            result = _BatchResult()
            exhausted = None
            try:
                self._fetch(batch, result)
                self._fetch_deferred(result)
            except BudgetExhaustedError as e:
                # The batch may be partly done.
                exhausted = e

            yield from result.infos

            if result.checked and self._on_checked is not None:
                self._on_checked(result.checked)

            if self._on_failed is not None:
                for reason, codes in result.failed.items():
                    self._on_failed(codes, reason)

            if exhausted is not None:
                raise exhausted

            if self._on_batch_done is not None:
                self._on_batch_done(len(batch))

    def _request(
        self,
        sku_codes: Sequence[str],
        result: _BatchResult,
        wanted: Sequence[str],
    ) -> Response | None:
        """Ask about the SKUs `sku_codes`, of which only `wanted` are of interest.

        Return the response, or None after recording in `result` the failure of
        `wanted`."""
        try:
            return _request_with_retries(
                lambda: request_price_availability(self._fetcher, sku_codes),
                f"Price request of {len(sku_codes)} SKU(s) from {sku_codes[0]}",
                self._stats,
                _is_price_answer,
            )
        except RequestFailedException as e:
            result.add_failure(wanted, str(e))
            return None

    def _fetch(self, sku_codes: Sequence[str], result: _BatchResult):
        """Ask about the SKUs `sku_codes` and add the outcome to `result`."""
        response = self._request(sku_codes, result, sku_codes)
        if response is None:
            return

        if response.status_code == 400:
            self._fetch_refused(sku_codes, result)
            return

        self._handle(response, sku_codes, sku_codes, result)

    def _handle(
        self,
        response: Response,
        asked: Sequence[str],
        wanted: Sequence[str],
        result: _BatchResult,
    ):
        """Add to `result` what a response, not a refusal, says about the SKUs
        `wanted`, among those `asked` about."""
        # The retailer leaves the SKUs it doesn't know out of its responses, but
        # fails the request if that leaves none.
        if response.status_code != 200:
            logger.debug(f"No price info for the SKUs {wanted}")
            result.checked += wanted
            return

        self._parse(response, asked, wanted, result)

    def _fetch_refused(self, sku_codes: Sequence[str], result: _BatchResult):
        """Go on after the refusal (HTTP 400) of a request about `sku_codes`.

        The retailer was observed (2026-12-01) to refuse the requests whose first
        SKU is among some valid ones, and to answer about these when they come
        later.  Ask again with a different SKU first."""
        if len(sku_codes) > 1:
            logger.debug("Asking again about a refused batch, its first SKU last")
            rotated = [*sku_codes[1:], sku_codes[0]]
            response = self._request(rotated, result, sku_codes)
            if response is None:
                return

            if response.status_code != 400:
                self._handle(response, rotated, sku_codes, result)
                return

            # Several SKUs refusing to come first.  Split the batch, to bring each
            # of them to the front of a request of its own.
            logger.debug("Asking again about a refused batch in halves")
            middle = len(sku_codes) // 2
            self._fetch(sku_codes[:middle], result)
            self._fetch(sku_codes[middle:], result)
            return

        # A single SKU is first.  It needs another one before it, which is not
        # known yet if all the SKUs asked about so far were refused.
        if self._companion is None:
            result.deferred += sku_codes
            return

        self._fetch_behind_companion(sku_codes[0], result)

    def _fetch_behind_companion(self, code: str, result: _BatchResult):
        """Ask about the SKU `code` that refuses to come first."""
        assert self._companion is not None
        asked = [self._companion, code]
        response = self._request(asked, result, [code])
        if response is None:
            return

        if response.status_code == 400:
            # Refused wherever it is: the SKU has no price info.
            logger.debug(f"No price info for the SKU {code}")
            result.checked.append(code)
            return

        self._handle(response, asked, [code], result)

    def _fetch_deferred(self, result: _BatchResult):
        """Ask about the SKUs which had to wait for another one to come first."""
        deferred, result.deferred = result.deferred, []
        for code in deferred:
            if self._companion is None:
                # Nothing is known to answer when first, so the SKU can't be asked
                # about.  Don't take it for a SKU without a price.
                result.add_failure([code], _NO_COMPANION_REASON)
            else:
                self._fetch_behind_companion(code, result)

    def _parse(
        self,
        response: Response,
        asked: Sequence[str],
        wanted: Sequence[str],
        result: _BatchResult,
    ):
        """Add to `result` what a response says about the SKUs `wanted`, among
        those `asked` about."""
        sku_codes = wanted
        # The SKUs asked about only to come first.
        others = set(asked) - set(wanted)
        # Codes of all the items, those of the others included.
        item_codes: set[str] = set()
        infos: list[PriceInfo] = []
        # The SKUs whose description can't be understood.
        bad_codes: list[str] = []
        error = None

        try:
            for item in response.json().at("skus", tjson.ArrayVal).iter(tjson.ObjVal):
                info = PriceInfo(item)
                item_codes.add(info.code)
                if info.code in others:
                    continue

                try:
                    # Check that everything we use can be read.
                    _ = info.code, info.price, info.in_promo
                    infos.append(info)
                except (KeyError, TypeError, ValueError) as e:
                    error = e
                    bad_codes.append(info.code)
        except (KeyError, TypeError, ValueError) as e:
            # Nothing can be told about the SKUs not understood so far.
            error = e
            understood = {info.code for info in infos}
            bad_codes = [code for code in sku_codes if code not in understood]

        if asked[0] in item_codes:
            self._companion = asked[0]

        result.infos += infos
        result.checked += [code for code in sku_codes if code not in bad_codes]
        answered = {info.code for info in infos}.union(bad_codes)
        unanswered = [code for code in sku_codes if code not in answered]
        if unanswered:
            logger.debug(f"Nothing said about the SKUs {', '.join(unanswered)}")

        if error is None:
            self._stats.num_consecutive_unexpected = 0
            return

        reason = f"unexpected response format ({_error_message(error)})"
        logger.warning(f"Price of {len(bad_codes)} SKU(s): {reason}")
        logger.debug(response.text[:_MAX_LOGGED_BODY])
        result.add_failure(bad_codes, reason)

        if infos:
            self._stats.num_consecutive_unexpected = 0
            return

        self._stats.num_consecutive_unexpected += 1
        if self._stats.num_consecutive_unexpected >= _MAX_CONSECUTIVE_UNEXPECTED:
            raise UnexpectedFormatException(
                f"{self._stats.num_consecutive_unexpected} responses in a row had an "
                f"unexpected format, the latest: {_error_message(error)}"
            )


@dataclasses.dataclass
class _BatchResult:
    """What was obtained about a batch of SKUs."""

    infos: list[PriceInfo] = dataclasses.field(default_factory=list)
    checked: list[str] = dataclasses.field(default_factory=list)
    # Codes of the SKUs whose price couldn't be obtained, by reason.
    failed: dict[str, list[str]] = dataclasses.field(default_factory=dict)
    # Codes of the SKUs refused when asked first, to ask about later.
    deferred: list[str] = dataclasses.field(default_factory=list)

    def add_failure(self, sku_codes: Sequence[str], reason: str):
        self.failed.setdefault(reason, []).extend(sku_codes)
