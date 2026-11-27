"""Render responses of the retailer's API in a human readable form.

Each function takes a decoded response and returns the lines to print."""


def _format_price(price: dict | None) -> str:
    """Format a price object, as found in various responses."""
    if price is None:
        return "-"

    if price.get("value") is not None:
        return f"${price['value']:.2f}"

    low = price.get("minPrice")
    high = price.get("maxPrice")
    if low is not None and high is not None:
        return f"${low:.2f}-${high:.2f}"

    # Products with multiple SKUs may only give the lowest price.
    if low is not None:
        return f"from ${low:.2f}"

    return "-"


def _format_table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    """Format rows in aligned columns."""
    all_rows = [header, *rows]
    widths = [max(len(row[i]) for row in all_rows) for i in range(len(header))]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
        for row in all_rows
    ]


def format_categories(response: dict) -> list[str]:
    """Format the category tree, drawn like the output of the `tree` command."""
    lines = ["Categories"]

    def add(categories: list[dict], prefix: str):
        ordered = sorted(categories, key=lambda c: c["name"])
        for index, category in enumerate(ordered):
            last = index == len(ordered) - 1
            branch = "└── " if last else "├── "
            lines.append(f"{prefix}{branch}{category['name']} ({category['id']})")
            add(category["subcategories"], prefix + ("    " if last else "│   "))

    add(response["categories"], "")
    return lines


def format_category_products(response: dict, page: int) -> list[str]:
    """Format one page of the products of a category."""
    products = response.get("products") or []
    num_pages = response.get("pagination", {}).get("total")
    lines = [f"{response['resultCount']} products, page {page} of {num_pages}"]

    if products:
        rows = [
            (p["code"], _format_price(p.get("currentPrice")), p["title"])
            for p in products
        ]
        lines.append("")
        lines += _format_table(("CODE", "PRICE", "NAME"), rows)

    return lines


def format_product(response: dict) -> list[str]:
    """Format the description of a product and its SKUs."""
    fields = [
        ("Name", response["name"]),
        ("Code", response["code"]),
        ("Brand", (response.get("brand") or {}).get("label")),
        (
            "Category",
            # The last breadcrumb is the product itself.
            " > ".join(
                b["label"]
                for b in response.get("breadcrumbList") or []
                if b.get("categoryId")
            ),
        ),
        ("Price", _format_price(response.get("currentPrice"))),
        ("URL", response.get("pdpUrl")),
    ]
    lines = [f"{name + ':':10}{value}" for name, value in fields if value]

    rows = [
        (sku["code"], sku["formattedCode"], sku.get("name") or "")
        for sku in response.get("skus") or []
    ]
    lines.append("")
    if rows:
        lines += _format_table(("SKU", "FORMATTED", "NAME"), rows)
    else:
        lines.append("No SKUs")

    return lines


def format_prices(response: dict) -> list[str]:
    """Format the price of some SKUs."""
    rows = [
        (
            sku["code"],
            _format_price(sku.get("currentPrice")),
            _format_price(sku.get("originalPrice")),
            sku.get("priceValidUntil") or "-",
        )
        for sku in response["skus"]
    ]
    if not rows:
        return ["No prices"]

    return _format_table(("SKU", "PRICE", "ORIGINAL", "VALID UNTIL"), rows)
