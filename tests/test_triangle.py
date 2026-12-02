import datetime
import decimal
import json
import re

import pytest

from canadiantracker import fetch, tjson, triangle


def _search_result(**kwargs: object) -> dict:
    return {
        "code": "1234567P",
        "title": "Hello",
        "badges": [],
        "url": "/foo",
        "isMultiSku": False,
        "skuId": "765-4321-0",
        "extraInfo": [{"skuId": "7654321"}],
        "currentPrice": {"value": decimal.Decimal("49.99")},
        "isOnSale": True,
        **kwargs,
    }


def _product(result: dict) -> triangle.Product:
    return triangle.Product.from_search_result(
        tjson.wrap(result, expected_type=tjson.ObjVal)
    )


def test_single_sku_search_result():
    product = _product(_search_result())
    assert product.is_multi_sku is False
    assert product.sku
    assert product.sku.code == "7654321"
    assert product.sku.formatted_code == "765-4321-0"
    assert product.price == decimal.Decimal("49.99")
    assert product.in_promo


@pytest.mark.parametrize(
    "fields",
    [
        {"isMultiSku": True},
        {"isMultiSku": None},
        {"skuId": "765-4321X"},
        {"skuId": None},
        {"extraInfo": []},
    ],
)
def test_search_result_without_sku(fields: dict):
    product = _product(_search_result(**fields))
    assert product.sku is None
    assert product.price is None


def test_search_result_without_price():
    result = _search_result(currentPrice={"value": None})
    product = _product(result)
    assert product.sku
    assert product.price is None


def _fake_api(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the API with a small category tree, whose categories have no
    products.  Return the list receiving the IDs of the listed categories."""
    tree = {
        "categories": [
            {
                "id": "A",
                "name": "A",
                "subcategories": [
                    {
                        "id": "B",
                        "name": "B",
                        "subcategories": [
                            {"id": "D", "name": "D", "subcategories": []}
                        ],
                    }
                ],
            },
            {"id": "C", "name": "C", "subcategories": []},
        ]
    }
    listed = []
    monkeypatch.setattr(triangle.time, "sleep", lambda seconds: None)

    def products(
        f: fetch.Fetcher, category_id: str, page_number: int
    ) -> fetch.Response:
        listed.append(category_id)
        body = {"pagination": {"total": 1}, "products": []}
        return fetch.Response(200, json.dumps(body))

    monkeypatch.setattr(
        triangle,
        "request_categories",
        lambda f: fetch.Response(200, json.dumps(tree)),
    )
    monkeypatch.setattr(triangle, "request_category_products", products)
    return listed


@pytest.mark.parametrize(
    "levels, selectors, expected",
    [
        (None, None, ["A", "B", "D", "C"]),
        ([2], None, ["B"]),
        (None, ["C", "B", "C"], ["B", "C"]),
        (None, ["A"], ["A"]),
        (None, ["A/*"], ["B"]),
        (None, ["A/**"], ["B", "D"]),
        (None, ["A/*/*"], ["D"]),
        (None, ["A/**/*"], ["D"]),
        (None, ["*"], ["A", "C"]),
        (None, ["*/*"], ["B"]),
        (None, ["**"], ["A", "B", "D", "C"]),
        (None, ["C", "B/**", "B"], ["B", "D", "C"]),
    ],
)
def test_category_selection(
    monkeypatch: pytest.MonkeyPatch,
    levels: list[int] | None,
    selectors: list[str] | None,
    expected: list[str],
):
    listed = _fake_api(monkeypatch)
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(), levels, category_selectors=selectors
    )
    assert list(inventory) == []
    # Categories without products give a single page, requested once.
    assert listed == expected


@pytest.mark.parametrize(
    "selector, reason",
    [
        ("X", "unknown category X"),
        ("X/*", "unknown category X"),
        ("A/B", "instead of `B`"),
        ("A+", "unknown category"),
        ("A/", "instead of ``"),
        ("C/*", "no category matches"),
    ],
)
def test_invalid_category_selector(
    monkeypatch: pytest.MonkeyPatch, selector: str, reason: str
):
    _fake_api(monkeypatch)
    with pytest.raises(triangle.InvalidCategorySelectorError, match=re.escape(reason)):
        triangle.ProductInventory(
            fetch.CurlFetcher(), None, category_selectors=["A", selector]
        )


def test_page_callback(monkeypatch: pytest.MonkeyPatch):
    _fake_api(monkeypatch)

    def products(
        f: fetch.Fetcher, category_id: str, page_number: int
    ) -> fetch.Response:
        body = {"pagination": {"total": 2}, "products": []}
        return fetch.Response(200, json.dumps(body))

    monkeypatch.setattr(triangle, "request_category_products", products)
    categories = []
    counts = []
    pages = []
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(),
        None,
        category_selectors=["B", "C"],
        on_categories=categories.append,
        on_page_count=lambda *args: counts.append(args),
        on_page=pages.append,
    )
    assert list(inventory) == []
    assert categories == [[("A > B", 2), ("C", 1)]]
    assert counts == [("A > B", 2, 1, 2), ("C", 2, 2, 2)]
    assert pages == [
        triangle.PageProgress("A > B", 2, 1, 2, 1, 2, 1, 4),
        triangle.PageProgress("A > B", 2, 1, 2, 2, 2, 2, 4),
        triangle.PageProgress("C", 1, 2, 2, 1, 2, 3, 4),
        triangle.PageProgress("C", 1, 2, 2, 2, 2, 4, 4),
    ]


@pytest.mark.parametrize(
    "counted, listed, max_pages, expected",
    [
        # The category gained or lost pages after they were counted.
        (2, 3, 0, [(1, 2), (2, 3), (3, 3)]),
        (3, 2, 0, [(1, 3), (2, 2)]),
        # An empty category.
        (0, 0, 0, [(1, 1)]),
        (5, 5, 2, [(1, 2), (2, 2)]),
    ],
)
def test_total_pages(
    monkeypatch: pytest.MonkeyPatch,
    counted: int,
    listed: int,
    max_pages: int,
    expected: list[tuple[int, int]],
):
    _fake_api(monkeypatch)

    def products(
        f: fetch.Fetcher, category_id: str, page_number: int
    ) -> fetch.Response:
        total = counted if page_number == 1 else listed
        # Full pages, so that none is requested again.
        size = 48 if total else 0
        body = {
            "pagination": {"total": total},
            "products": [_search_result(type="PRODUCT")] * size,
        }
        return fetch.Response(200, json.dumps(body, default=float))

    monkeypatch.setattr(triangle, "request_category_products", products)
    pages = []
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(),
        None,
        category_selectors=["C"],
        dev_max_pages_per_category=max_pages,
        on_page=lambda p: pages.append((p.total_page, p.num_total_pages)),
    )
    list(inventory)
    assert pages == expected


def test_balloon_bouquet_search_result():
    result = _search_result(
        code="1234567Q", skuId="765-4321-B", extraInfo=[{"skuId": "7654321B"}]
    )
    product = _product(result)
    assert product.sku
    assert product.sku.code == "7654321B"
    assert product.price == decimal.Decimal("49.99")


@pytest.mark.parametrize(
    "page_sizes, expected_requests, expected_products, incomplete",
    [
        # The last page can be short.
        ([[48], [3]], [1, 2], 51, []),
        # An empty page, complete when asked again.
        ([[0, 48], [3]], [1, 1, 2], 51, []),
        # A page that stays short: the most complete response is used.
        ([[0, 10, 0, 0, 0], [3]], [1, 1, 1, 1, 1, 2], 13, [("C", 1, 2, 10)]),
    ],
)
def test_incomplete_page(
    monkeypatch: pytest.MonkeyPatch,
    page_sizes: list[list[int]],
    expected_requests: list[int],
    expected_products: int,
    incomplete: list[tuple],
):
    _fake_api(monkeypatch)
    sizes = [list(s) for s in page_sizes]
    requests = []

    def products(
        f: fetch.Fetcher, category_id: str, page_number: int
    ) -> fetch.Response:
        requests.append(page_number)
        size = sizes[page_number - 1].pop(0)
        body = {
            "pagination": {"total": len(sizes)},
            "products": [_search_result(type="PRODUCT")] * size,
        }
        return fetch.Response(200, json.dumps(body, default=float))

    monkeypatch.setattr(triangle, "request_category_products", products)
    reported = []
    stats = triangle.ListingStats()
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(),
        None,
        category_selectors=["C"],
        on_incomplete_page=lambda *args: reported.append(args),
        stats=stats,
    )
    assert len(list(inventory)) == expected_products
    assert requests == expected_requests
    assert reported == incomplete
    assert stats.num_categories_listed == 1
    assert stats.num_pages_listed == stats.num_pages == 2
    assert stats.num_incomplete_pages == len(incomplete)
    # The category tree is requested, then each page.
    assert stats.num_requests == 1 + len(expected_requests)
    assert stats.num_repeated_requests == len(expected_requests) - 2


def test_listing_objection(monkeypatch: pytest.MonkeyPatch):
    _fake_api(monkeypatch)
    statuses = [429, 503, 200]

    def products(
        f: fetch.Fetcher, category_id: str, page_number: int
    ) -> fetch.Response:
        status = statuses.pop(0)
        if status != 200:
            return fetch.Response(status, "Slow down")
        body = {"pagination": {"total": 1}, "products": []}
        return fetch.Response(200, json.dumps(body))

    monkeypatch.setattr(triangle, "request_category_products", products)
    stats = triangle.ListingStats()
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(), None, category_selectors=["C"], stats=stats
    )
    assert list(inventory) == []
    assert not statuses
    assert stats.num_error_responses == 2
    assert stats.num_categories_listed == 1


def test_oldest_listed_first(monkeypatch: pytest.MonkeyPatch):
    listed = _fake_api(monkeypatch)
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(),
        None,
        category_attempt_times={
            "A": datetime.datetime(2026, 1, 2),
            "D": datetime.datetime(2026, 1, 1),
        },
    )
    list(inventory)
    assert listed == ["B", "C", "D", "A"]


def test_count_pages_while_listing(monkeypatch: pytest.MonkeyPatch):
    listed = _fake_api(monkeypatch)
    counts: list[tuple[str, int]] = []
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(),
        None,
        category_selectors=["B", "C"],
        count_pages_first=False,
        on_page_count=lambda *args: counts.append((args[0], len(listed))),
        on_page=lambda p: counts.append((p.category_name, len(listed))),
    )
    list(inventory)
    # B is listed entirely before C is requested.
    assert counts == [("A > B", 1), ("A > B", 1), ("C", 2), ("C", 2)]


def test_price_budget_exhausted(monkeypatch: pytest.MonkeyPatch):
    """What was obtained about a batch is kept when the budget runs out in the
    middle of it."""
    requests: list[list[str]] = []

    def prices(f: fetch.Fetcher, sku_codes: list[str]) -> fetch.Response:
        requests.append(list(sku_codes))
        if len(sku_codes) > 1:
            return fetch.Response(400, "Bad request")
        if sku_codes == ["2"]:
            raise fetch.BudgetExhaustedError("Limit")
        sku = {"code": sku_codes[0], "currentPrice": None}
        return fetch.Response(200, json.dumps({"skus": [sku]}))

    monkeypatch.setattr(triangle, "request_price_availability", prices)
    checked: list[str] = []
    codes: list[str] = []
    fetcher = triangle.PriceFetcher(
        fetch.CurlFetcher(), iter(["1", "2", "3"]), on_checked=checked.extend
    )
    with pytest.raises(fetch.BudgetExhaustedError):
        for info in fetcher:
            codes.append(info.code)

    assert codes == checked == ["1"]
    assert requests == [
        ["1", "2", "3"],
        ["2", "3", "1"],
        ["1"],
        ["2", "3"],
        ["3", "2"],
        ["2"],
    ]


def _fake_pages(
    monkeypatch: pytest.MonkeyPatch, num_pages: int
) -> list[tuple[str, int]]:
    """Give each category `num_pages` full pages.  Return the list receiving the
    requested categories and pages."""
    _fake_api(monkeypatch)
    requested: list[tuple[str, int]] = []

    def products(
        f: fetch.Fetcher, category_id: str, page_number: int
    ) -> fetch.Response:
        requested.append((category_id, page_number))
        full = page_number <= num_pages
        body = {
            "pagination": {"total": num_pages},
            "products": [_search_result(type="PRODUCT")] * (48 if full else 0),
        }
        return fetch.Response(200, json.dumps(body, default=float))

    monkeypatch.setattr(triangle, "request_category_products", products)
    return requested


@pytest.mark.parametrize("count_pages_first", [False, True])
@pytest.mark.parametrize("incomplete", [False, True])
def test_resume(
    monkeypatch: pytest.MonkeyPatch, count_pages_first: bool, incomplete: bool
):
    requested = _fake_pages(monkeypatch, 3)
    progress: list[tuple[str, triangle.ResumePoint]] = []
    listed: list[str] = []
    failed: list[str] = []
    pages: list[triangle.PageProgress] = []
    stats = triangle.ListingStats()
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(),
        None,
        category_selectors=["B", "C"],
        category_resume_points={"C": triangle.ResumePoint(2, incomplete)},
        on_category_progress=lambda *args: progress.append(args),
        on_category_listed=listed.append,
        on_category_failed=failed.append,
        count_pages_first=count_pages_first,
        on_page=pages.append,
        stats=stats,
    )

    assert len(list(inventory)) == 5 * 48
    # C is resumed, and so comes first.
    assert sorted(requested[:5]) == [("B", 1), ("B", 2), ("B", 3), ("C", 2), ("C", 3)]
    assert (pages[0].category_name, pages[0].page) == ("C", 2)
    assert progress == [
        ("C", triangle.ResumePoint(3, incomplete)),
        ("B", triangle.ResumePoint(2, False)),
        ("B", triangle.ResumePoint(3, False)),
    ]
    assert listed == (["B"] if incomplete else ["C", "B"])
    assert failed == (["C"] if incomplete else [])
    assert stats.num_resumed_categories == 1
    assert stats.num_pages == stats.num_pages_listed == 5
    assert pages[-1].num_total_pages == 5


@pytest.mark.parametrize(
    "num_pages, listed",
    [
        # The category shrank.
        (2, [1, 2]),
        # It no longer has any page.
        (0, [1]),
    ],
)
def test_resume_missing_page(
    monkeypatch: pytest.MonkeyPatch, num_pages: int, listed: list[int]
):
    requested = _fake_pages(monkeypatch, num_pages)
    stats = triangle.ListingStats()
    inventory = triangle.ProductInventory(
        fetch.CurlFetcher(),
        None,
        category_selectors=["C"],
        category_resume_points={"C": triangle.ResumePoint(3, True)},
        stats=stats,
    )
    list(inventory)
    # The missing page is requested a few times before giving up on it.
    assert [page for _, page in requested] == [3] * 5 + listed
    assert stats.num_resumed_categories == 0


def _prices_fake(
    monkeypatch: pytest.MonkeyPatch, refused_first: set[str]
) -> list[list[str]]:
    """Make the retailer refuse the requests starting with one of the SKUs
    `refused_first`.  Return the list receiving the requests."""
    requests: list[list[str]] = []

    def prices(f: fetch.Fetcher, sku_codes: list[str]) -> fetch.Response:
        requests.append(list(sku_codes))
        if sku_codes[0] in refused_first:
            return fetch.Response(400, "Bad request")
        skus = [{"code": c, "currentPrice": {"value": 1}} for c in sku_codes]
        return fetch.Response(200, json.dumps({"skus": skus}, default=float))

    monkeypatch.setattr(triangle, "request_price_availability", prices)
    return requests


def test_price_batches(monkeypatch: pytest.MonkeyPatch):
    requests = _prices_fake(monkeypatch, set())
    codes = [f"{i:07}" for i in range(250)]
    fetcher = triangle.PriceFetcher(fetch.CurlFetcher(), iter(codes))

    assert [info.code for info in fetcher] == codes
    # The API ignores the SKUs after the 100th.
    assert [len(r) for r in requests] == [100, 100, 50]


def _fetch_prices(
    codes: list[str],
) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """Return the codes of the SKUs priced, of those checked, and the failures."""
    checked: list[str] = []
    failed: dict[str, list[str]] = {}
    fetcher = triangle.PriceFetcher(
        fetch.CurlFetcher(),
        iter(codes),
        on_checked=checked.extend,
        on_failed=lambda codes, reason: failed.setdefault(reason, []).extend(codes),
    )
    return [info.code for info in fetcher], checked, failed


def test_price_refused_first(monkeypatch: pytest.MonkeyPatch):
    """A SKU refused when first is asked about again, last."""
    requests = _prices_fake(monkeypatch, {"1"})
    codes = [str(i) for i in range(1, 9)]

    priced, checked, failed = _fetch_prices(codes)

    assert requests == [codes, [*codes[1:], "1"]]
    assert sorted(priced) == sorted(checked) == sorted(codes)
    assert not failed


def test_price_several_refused_first(monkeypatch: pytest.MonkeyPatch):
    """Several SKUs refused when first end up after another one."""
    requests = _prices_fake(monkeypatch, {"1", "2"})
    codes = [str(i) for i in range(1, 9)]

    priced, checked, failed = _fetch_prices(codes)

    assert requests == [
        codes,
        [*codes[1:], "1"],
        ["1", "2", "3", "4"],
        ["2", "3", "4", "1"],
        ["1", "2"],
        ["2", "1"],
        ["1"],
        ["2"],
        ["3", "4"],
        ["5", "6", "7", "8"],
        # With 3 in front, the first of the last request that answered.
        ["5", "1"],
        ["5", "2"],
    ]
    assert sorted(priced) == sorted(checked) == sorted(codes)
    assert not failed


def test_price_refused_alone_in_a_batch(monkeypatch: pytest.MonkeyPatch):
    """The last SKU of the batches, alone in its own, is asked about after the first
    one of the previous batch."""
    requests = _prices_fake(monkeypatch, {"100"})
    codes = [str(i) for i in range(101)]

    priced, checked, failed = _fetch_prices(codes)

    assert requests[1:] == [["100"], ["0", "100"]]
    assert sorted(priced) == sorted(checked) == sorted(codes)


def test_price_always_refused(monkeypatch: pytest.MonkeyPatch):
    """SKUs refused even behind another one have no price info."""

    def prices(f: fetch.Fetcher, sku_codes: list[str]) -> fetch.Response:
        if "9" in sku_codes:
            return fetch.Response(400, "Bad request")
        skus = [{"code": c, "currentPrice": {"value": 1}} for c in sku_codes]
        return fetch.Response(200, json.dumps({"skus": skus}, default=float))

    monkeypatch.setattr(triangle, "request_price_availability", prices)

    priced, checked, failed = _fetch_prices(["1", "2", "9"])

    assert priced == ["1", "2"]
    assert sorted(checked) == ["1", "2", "9"]
    assert not failed


def test_price_refused_without_companion(monkeypatch: pytest.MonkeyPatch):
    """When all the SKUs are refused first, they are reported, not taken for
    having no price."""
    _prices_fake(monkeypatch, {"1", "2"})

    priced, checked, failed = _fetch_prices(["1", "2"])

    assert priced == checked == []
    assert failed == {triangle._NO_COMPANION_REASON: ["1", "2"]}
