import pytest
from click.testing import CliRunner

from canadiantracker import fetch, tjson, triangle
from canadiantracker.cli import api_format, cli


def _obj(value: dict) -> tjson.ObjVal:
    return tjson.wrap(value, expected_type=tjson.ObjVal)


def test_categories_tree():
    def category(name: str, *subcategories: dict) -> dict:
        return {"name": name, "id": name.lower(), "subcategories": list(subcategories)}

    response = {
        "categories": [
            category("D", category("E")),
            category("A", category("C"), category("B", category("F"))),
        ]
    }
    assert api_format.format_categories(_obj(response)) == [
        "Categories",
        "├── A (a)",
        "│   ├── B (b)",
        "│   │   └── F (f)",
        "│   └── C (c)",
        "└── D (d)",
        "    └── E (e)",
    ]


def test_category_products_prices():
    def product(code: str, price: dict | None) -> dict:
        return {"code": code, "title": "Thing", "currentPrice": price}

    response = {
        "resultCount": 4,
        "pagination": {"total": 1},
        "products": [
            product("1", {"value": 5, "minPrice": None, "maxPrice": None}),
            product("2", {"value": None, "minPrice": 1.5, "maxPrice": 20}),
            product("3", None),
            product("4", {"value": None, "minPrice": 4.99, "maxPrice": None}),
        ],
    }
    assert api_format.format_category_products(_obj(response), 1) == [
        "4 products, page 1 of 1",
        "",
        "CODE  PRICE         NAME",
        "1     $5.00         Thing",
        "2     $1.50-$20.00  Thing",
        "3     -             Thing",
        "4     from $4.99    Thing",
    ]


@pytest.mark.parametrize(
    "args, status, body, exit_code, output",
    [
        (["--raw"], 200, '{"a":  1}', 0, '{"a":  1}'),
        ([], 403, "Denied", 1, "DeniedError: got status code 403\n"),
        ([], 200, "{}", 1, "unexpected response format"),
        ([], 200, "not JSON", 1, "unexpected response format"),
        ([], 200, '{"categories": []}', 0, "Categories\n"),
    ],
)
def test_command_output(
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    status: int,
    body: str,
    exit_code: int,
    output: str,
):
    monkeypatch.setattr(
        triangle, "request_categories", lambda f: fetch.Response(status, body)
    )
    result = CliRunner().invoke(cli, ["api", "categories", *args])
    assert result.exit_code == exit_code
    assert output in result.output
