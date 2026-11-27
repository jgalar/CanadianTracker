"""Render responses of the retailer's API in a human readable form.

Each function takes a decoded response and returns the lines to print."""

from canadiantracker import tjson


def _opt_str(obj: tjson.ObjVal, key: str) -> str | None:
    """Return the string having the key `key`, if any."""
    val = obj.opt_at(key, tjson.StrVal)
    return None if val is None else val.val


def _format_price(price: tjson.ObjVal | None) -> str:
    """Format a price object, as found in various responses."""
    if price is None:
        return "-"

    value = price.opt_at("value", tjson.NumberVal)
    if value is not None:
        return f"${value.as_decimal:.2f}"

    low = price.opt_at("minPrice", tjson.NumberVal)
    high = price.opt_at("maxPrice", tjson.NumberVal)
    if low is not None and high is not None:
        return f"${low.as_decimal:.2f}-${high.as_decimal:.2f}"

    # Products with multiple SKUs may only give the lowest price.
    if low is not None:
        return f"from ${low.as_decimal:.2f}"

    return "-"


def _format_table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    """Format rows in aligned columns."""
    all_rows = [header, *rows]
    widths = [max(len(row[i]) for row in all_rows) for i in range(len(header))]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
        for row in all_rows
    ]


def format_categories(response: tjson.ObjVal) -> list[str]:
    """Format the category tree, drawn like the output of the `tree` command."""
    lines = ["Categories"]

    def add(categories: tjson.ArrayVal, prefix: str):
        ordered = sorted(
            categories.iter(tjson.ObjVal),
            key=lambda c: c.at("name", tjson.StrVal).val,
        )
        for index, category in enumerate(ordered):
            last = index == len(ordered) - 1
            branch = "└── " if last else "├── "
            name = category.at("name", tjson.StrVal)
            category_id = category.at("id", tjson.StrVal)
            lines.append(f"{prefix}{branch}{name} ({category_id})")
            add(
                category.at("subcategories", tjson.ArrayVal),
                prefix + ("    " if last else "│   "),
            )

    add(response.at("categories", tjson.ArrayVal), "")
    return lines


def format_category_products(response: tjson.ObjVal, page: int) -> list[str]:
    """Format one page of the products of a category."""
    products = response.opt_at("products", tjson.ArrayVal)
    pagination = response.opt_at("pagination", tjson.ObjVal)
    num_pages = None
    if pagination is not None:
        total = pagination.opt_at("total", tjson.IntVal)
        if total is not None:
            num_pages = total.val

    count = response.at("resultCount", tjson.IntVal).val
    lines = [f"{count} products, page {page} of {num_pages}"]

    if products:
        rows = [
            (
                p.at("code", tjson.StrVal).val,
                _format_price(p.opt_at("currentPrice", tjson.ObjVal)),
                p.at("title", tjson.StrVal).val,
            )
            for p in products.iter(tjson.ObjVal)
        ]
        lines.append("")
        lines += _format_table(("CODE", "PRICE", "NAME"), rows)

    return lines


def format_product(response: tjson.ObjVal) -> list[str]:
    """Format the description of a product and its SKUs."""
    brand = response.opt_at("brand", tjson.ObjVal)
    categories: list[str] = []
    breadcrumbs = response.opt_at("breadcrumbList", tjson.ArrayVal)
    if breadcrumbs is not None:
        # The last breadcrumb is the product itself.
        categories = [
            b.at("label", tjson.StrVal).val
            for b in breadcrumbs.iter(tjson.ObjVal)
            if _opt_str(b, "categoryId")
        ]

    fields = [
        ("Name", response.at("name", tjson.StrVal).val),
        ("Code", response.at("code", tjson.StrVal).val),
        ("Brand", None if brand is None else _opt_str(brand, "label")),
        ("Category", " > ".join(categories)),
        ("Price", _format_price(response.opt_at("currentPrice", tjson.ObjVal))),
        ("URL", _opt_str(response, "pdpUrl")),
    ]
    lines = [f"{name + ':':10}{value}" for name, value in fields if value]

    rows: list[tuple[str, ...]] = []
    skus = response.opt_at("skus", tjson.ArrayVal)
    if skus is not None:
        rows = [
            (
                sku.at("code", tjson.StrVal).val,
                sku.at("formattedCode", tjson.StrVal).val,
                _opt_str(sku, "name") or "",
            )
            for sku in skus.iter(tjson.ObjVal)
        ]

    lines.append("")
    if rows:
        lines += _format_table(("SKU", "FORMATTED", "NAME"), rows)
    else:
        lines.append("No SKUs")

    return lines


def format_prices(response: tjson.ObjVal) -> list[str]:
    """Format the price of some SKUs."""
    rows = [
        (
            sku.at("code", tjson.StrVal).val,
            _format_price(sku.opt_at("currentPrice", tjson.ObjVal)),
            _format_price(sku.opt_at("originalPrice", tjson.ObjVal)),
            _opt_str(sku, "priceValidUntil") or "-",
        )
        for sku in response.at("skus", tjson.ArrayVal).iter(tjson.ObjVal)
    ]
    if not rows:
        return ["No prices"]

    return _format_table(("SKU", "PRICE", "ORIGINAL", "VALID UNTIL"), rows)
