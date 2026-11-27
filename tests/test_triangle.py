import decimal

import pytest

from canadiantracker import triangle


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


def test_single_sku_search_result():
    product = triangle.Product.from_search_result(_search_result())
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
    product = triangle.Product.from_search_result(_search_result(**fields))
    assert product.sku is None
    assert product.price is None


def test_search_result_without_price():
    result = _search_result(currentPrice={"value": None})
    product = triangle.Product.from_search_result(result)
    assert product.sku
    assert product.price is None
