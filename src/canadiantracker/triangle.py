from __future__ import annotations

import decimal
import logging
import re
import time
from collections.abc import Iterable, Iterator, Sequence
from typing import Callable, Generator, Optional, Tuple

from canadiantracker.fetch import Fetcher, FetcherUnavailableError, Response

logger = logging.getLogger(__name__)


class _ProductCategory:
    """A category in the store's product hierarchy."""

    def __init__(self, id: str, name: str, subcategories: list[_ProductCategory]):
        self._id = id
        self._name = name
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
        "https://apim.canadiantire.ca/v1/category/api/v1/categories?lang=en_CA",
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
        f"https://apim.canadiantire.ca/v1/search/search?store=64&lang=en_CA&x1=ast-id-level-1&q1={category_id}&experience=category;count={_PRODUCTS_PER_PAGE};page={page_number}",
        headers=_base_headers,
    )


def request_product_family(fetcher: Fetcher, product_code: str) -> Response:
    """Request the description of a product, including its SKUs."""
    return fetcher.get(
        f"https://apim.canadiantire.ca/v1/product/api/v1/product/productFamily/{product_code}?baseStoreId=CTR&lang=en_CA&storeId=64",
        headers=_base_headers,
        timeout=10,
    )


def request_price_availability(fetcher: Fetcher, sku_codes: Sequence[str]) -> Response:
    """Request the price and availability of some SKUs (at most 50)."""
    url = "https://apim.canadiantire.ca/v1/product/api/v1/product/sku/PriceAvailability/?lang=en_CA&storeId=64"
    headers = _base_headers.copy()
    headers["content-type"] = "application/json"

    body = {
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
        raw_payload: str = "",
    ):
        self._code = code
        self._name = name
        self._is_in_clearance = is_in_clearance
        self._url = url
        self._is_multi_sku = is_multi_sku
        self._sku = sku
        self._price = price
        self._in_promo = in_promo
        self._raw_payload = raw_payload

    @classmethod
    def from_search_result(cls, result: dict) -> Product:
        """Create a Product from an entry of a product search response.

        The response must have been decoded with floats as Decimal."""
        is_multi_sku = result.get("isMultiSku")
        sku = None
        price = None

        # Search results describe the SKU and price of single-SKU products.
        if is_multi_sku is False:
            formatted_code = result.get("skuId") or ""
            extra_info = result.get("extraInfo") or []

            # The last character is a digit, or "B" for balloon bouquets.
            if re.fullmatch(r"\d{3}-\d{4}-[\dB]", formatted_code) and extra_info:
                sku = Sku(extra_info[0]["skuId"], formatted_code)
                value = (result.get("currentPrice") or {}).get("value")
                if value is not None:
                    price = decimal.Decimal(value)

        return cls(
            code=result["code"],
            name=result["title"],
            is_in_clearance="CLEARANCE" in result["badges"],
            url=result["url"],
            is_multi_sku=is_multi_sku,
            sku=sku,
            price=price,
            in_promo=bool(result.get("isOnSale")),
            raw_payload=str(result),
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
    def raw_payload(self) -> str:
        return self._raw_payload

    def __repr__(self):
        props = {
            "name": self.name,
            "code": self.code,
            "is_in_clearance": self._is_in_clearance,
        }
        return str(props)


class Sku:
    """A SKU returned by the Triangle API."""

    def __init__(self, code: str, formatted_code: str):
        self._code = code
        self._formatted_code = formatted_code

    @property
    def code(self) -> str:
        return self._code

    @property
    def formatted_code(self) -> str:
        return self._formatted_code

    def __repr__(self):
        props = {
            "code": self.code,
            "formatted_code": self.formatted_code,
        }
        return str(props)


class PriceInfo:
    """Price and availability info for a SKU returned by the Triangle API."""

    def __init__(self, result: dict):
        self._raw_payload = result

    @property
    def price(self) -> decimal.Decimal | None:
        current_price = self._raw_payload["currentPrice"]
        if current_price is None:
            return None

        value = current_price["value"]
        assert type(value) in [decimal.Decimal, int]
        return decimal.Decimal(value)

    @property
    def code(self) -> str:
        return self._raw_payload["code"]

    @property
    def in_promo(self) -> bool:
        return self._raw_payload["priceValidUntil"] is not None

    @property
    def raw_payload(self) -> str:
        return str(self._raw_payload)

    def __repr__(self) -> str:
        return str(self.__dict__)


class UnknownCategoryError(ValueError):
    """Raised when asking for categories that are not in the category tree."""

    def __init__(self, category_ids: list[str]):
        super().__init__(category_ids)
        self._category_ids = category_ids

    def __str__(self) -> str:
        return f"Unknown category: {', '.join(self._category_ids)}"


class ProductInventory(Iterable):
    """Iterates over all products in the store's inventory via the Triangle API."""

    def __init__(
        self,
        fetcher: Fetcher,
        category_levels_to_scrape: list[int] | None,
        dev_max_categories: int = 0,
        dev_max_pages_per_category: int = 0,
        on_page: Callable[[str, int, int, int], None] | None = None,
        category_ids: Sequence[str] | None = None,
        on_incomplete_page: Callable[[str, int, int, int], None] | None = None,
    ):
        """If `category_ids` is given, scrape those categories only, and ignore
        `category_levels_to_scrape`.  An ID followed by "+" also selects all the
        descendants of the category.  Otherwise, scrape the categories of the
        given levels, or all of them if it is None.

        Raise UnknownCategoryError if some of `category_ids` don't exist.

        `on_page` is called for each page of products received, before its
        products are yielded, with the full name of the category, its level in the
        category tree, the page number and the number of pages of the category.

        A page other than the last one having fewer products than expected is
        requested again.  If that doesn't help, `on_incomplete_page` is called
        with the full name of the category, the page number, the number of pages
        and the number of products obtained."""
        self._fetcher = fetcher
        self._on_page = on_page
        self._on_incomplete_page = on_incomplete_page
        self._dev_max_pages_per_category = dev_max_pages_per_category
        self._dev_max_categories = dev_max_categories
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
        categories = {}
        for cat, level in self._categories.iter_preorder():
            logger.debug(f"[{level}] {cat.id} - {cat.full_name}")
            categories[cat.id] = cat

        self._category_ids = None
        if category_ids is not None:
            self._category_ids = self._expand_category_ids(category_ids, categories)

        self._category_levels_to_scrape = category_levels_to_scrape
        logger.debug(f"Category levels to scrape: {self._category_levels_to_scrape}")

    def _fetch_categories(self) -> _ProductCategories:
        """Fetch the list of categories, create some objects out of it."""
        response = request_categories(self._fetcher)

        if response.status_code != 200:
            logger.error(response.text)
            raise RuntimeError("Failed to get category list")

        def _handle_categories(raw: list[dict]) -> list[_ProductCategory]:
            def _handle_one_category(raw: dict) -> _ProductCategory:
                subcats = _handle_categories(raw["subcategories"])
                return _ProductCategory(raw["id"], raw["name"], subcats)

            cats = []
            for c in raw:
                cats.append(_handle_one_category(c))
            cats.sort(key=lambda category: category.name)
            return cats

        categories = _handle_categories(response.json()["categories"])
        return _ProductCategories(categories)

    @staticmethod
    def _expand_category_ids(
        category_ids: Sequence[str], categories: dict[str, _ProductCategory]
    ) -> set[str]:
        """Return the IDs of the categories selected by `category_ids`."""
        selected = set()
        unknown_ids = []
        for requested_id in category_ids:
            category_id = requested_id.removesuffix("+")
            category = categories.get(category_id)
            if category is None:
                # The search API returns unrelated products for an unknown
                # category, so reject those.
                unknown_ids.append(category_id)
            elif category_id == requested_id:
                selected.add(category_id)
            else:
                selected.update(cat.id for cat, _ in category.iter_preorder(1))

        if unknown_ids:
            raise UnknownCategoryError(unknown_ids)

        return selected

    def _is_selected(self, category: _ProductCategory, level: int) -> bool:
        if self._category_ids is not None:
            return category.id in self._category_ids

        return (
            self._category_levels_to_scrape is None
            or level in self._category_levels_to_scrape
        )

    def __iter__(self) -> Iterator[Product]:
        num_categories_scraped = 0

        for cat, level in self._categories.iter_preorder():
            if not self._is_selected(cat, level):
                continue

            num_categories_scraped += 1

            page = 1
            num_pages = None

            # Attempts at getting the current page, and the most complete
            # response among them.
            tries = 0
            best_response = None

            while num_pages is None or page < (num_pages + 1):
                logger.debug(
                    f"Fetching listing of category {cat.full_name} (page {page}/{num_pages})"
                )
                try:
                    response = request_category_products(
                        self._fetcher, cat.id, page_number=page
                    )
                except FetcherUnavailableError:
                    raise
                except Exception as e:
                    logger.warning(
                        f"Request of page {page} of category {cat.full_name} failed with exception: {e}"
                    )
                    continue

                response = response.json(parse_float=decimal.Decimal)

                if num_pages is None:
                    num_pages = int(response["pagination"]["total"])

                # The API was observed to occasionally return an empty page in
                # the middle of a listing, and the full page when asked again.
                tries += 1
                if best_response is None or len(response["products"]) > len(
                    best_response["products"]
                ):
                    best_response = response

                num_products = len(best_response["products"])
                if page < num_pages and num_products < _PRODUCTS_PER_PAGE:
                    logger.warning(
                        f"Page {page}/{num_pages} of category {cat.full_name} has {len(response['products'])} products instead of {_PRODUCTS_PER_PAGE} (try {tries}/{_INCOMPLETE_PAGE_TRIES})"
                    )
                    if tries < _INCOMPLETE_PAGE_TRIES:
                        time.sleep(_INCOMPLETE_PAGE_DELAY)
                        continue

                    if self._on_incomplete_page is not None:
                        self._on_incomplete_page(
                            cat.full_name, page, num_pages, num_products
                        )

                response = best_response
                tries = 0
                best_response = None

                if self._on_page is not None:
                    self._on_page(cat.full_name, level, page, num_pages)

                for product in response["products"]:
                    assert product["type"] == "PRODUCT"

                    yield Product.from_search_result(product)

                if (
                    self._dev_max_pages_per_category != 0
                    and self._dev_max_pages_per_category == page
                ):
                    break

                page = page + 1

            if (
                self._dev_max_categories != 0
                and self._dev_max_categories == num_categories_scraped
            ):
                break


class NoSuchProductException(RuntimeError):
    """Raised when a product does not exist in the Triangle API."""

    pass


class UnknownProductErrorException(RuntimeError):
    """Raised when an unknown error occurs while fetching a product."""

    pass


class SkusInventory(Iterable):
    """Fetches all SKUs for a given product from the Triangle API."""

    def __init__(self, fetcher: Fetcher, product_code: str):
        self._fetcher = fetcher
        self._product_code = product_code

    def __iter__(self):
        for ntry in range(5):
            resp = request_product_family(self._fetcher, self._product_code)
            if resp.status_code == 404:
                raise NoSuchProductException
            if resp.status_code not in (200, 206):
                logger.error(f"Got status code {resp.status_code} on try {ntry}")
                time.sleep(5)
                continue

            resp = resp.json()
            # Some stale products didn't have a skus list in the response.  The
            # CT website was broken for those, so we just ignore them.
            if "skus" not in resp or resp["skus"] is None:
                return

            for sku in resp["skus"]:
                yield Sku(sku["code"], sku["formattedCode"])

            return

        raise UnknownProductErrorException


class _PriceQueryException(Exception):
    """Raised on a non-200 HTTP response when querying prices."""

    def __init__(self, msg: str, request_status_code: Optional[int] = None):
        super().__init__(msg, request_status_code)
        self._request_status_code = request_status_code

    @property
    def request_status_code(self) -> Optional[int]:
        return self._request_status_code


class PriceFetcher(Iterable):
    """Fetches price info for SKUs in batches from the Triangle API."""

    def __init__(self, fetcher: Fetcher, sku_codes: Iterator[str]):
        self._fetcher = fetcher
        self._sku_codes = sku_codes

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

    def _request_price_infos(self, sku_codes: Sequence[str]) -> Response:
        for ntry in range(5):
            logger.debug(
                f"Sending batched price info query request: ntry={ntry} batch_size={len(sku_codes)} sku_codes={sku_codes}"
            )
            try:
                response = request_price_availability(self._fetcher, sku_codes)
            except FetcherUnavailableError:
                raise
            except Exception as e:
                logger.warning(
                    f"Batched price info query request failed with exception: ntry={ntry} batch_size={len(sku_codes)} sku_codes={sku_codes}, exception={e}"
                )
                continue

            if response.status_code != 200:
                # Wait a bit before retrying, in case the admin is restarting the container.
                logger.error(f"Got status code {response.status_code} on try {ntry}")
                logger.error(response.text)

                if "Request failed with status code 404" in response.text:
                    raise _PriceQueryException("Failed to get product info", 404)
                elif response.status_code == 400:
                    raise _PriceQueryException(
                        "Failed to get product info", response.status_code
                    )

                time.sleep(5)
                continue

            return response

        raise _PriceQueryException("Failed to get product info")

    def _get_price_infos(
        self,
        sku_codes: Sequence[str],
    ) -> Sequence[PriceInfo]:
        try:
            response_skus = self._request_price_infos(sku_codes).json(
                parse_float=decimal.Decimal
            )["skus"]
            logger.debug(f"Received {len(response_skus)} price infos")
            return [PriceInfo(price_info) for price_info in response_skus]

        except _PriceQueryException as batch_query_exception:
            logger.warning(
                f"Price info query failed with status {batch_query_exception.request_status_code}"
            )
            if batch_query_exception.request_status_code == 400 and len(sku_codes) > 1:
                # Some SKUs are retired and probing their price will cause the server
                # to return an "internal error" if they are part as part of the
                # requested batch. In those cases, fallback to requesting the prices
                # one by one.
                logger.debug(
                    "Attempting to process failed price info query batch item by item"
                )
                price_infos = []
                for code in sku_codes:
                    try:
                        single_result = self._get_price_infos([code])
                        if single_result:
                            price_infos.append(single_result[0])
                        else:
                            logger.debug(
                                f"No price info returned for sku '{code}', skipping"
                            )
                    except _PriceQueryException as single_query_exception:
                        logger.warning(
                            f"Individual price info query failed with status {single_query_exception.request_status_code}"
                        )
                        if single_query_exception.request_status_code == 400:
                            logger.debug(f"Skipping price info query for sku '{code}'")
                            continue
                        else:
                            raise single_query_exception

                return price_infos
            else:
                raise batch_query_exception

    def __iter__(self) -> Iterator[PriceInfo]:
        # The API limits requests to 50 products
        for batch in self._batches(self._sku_codes, 50):
            try:
                for price_info in self._get_price_infos(batch):
                    yield price_info
            except _PriceQueryException:
                pass
