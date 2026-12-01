"""Show the progress of the `ct scrape` commands."""

import decimal
import logging
import sys
from collections.abc import Iterable
from typing import Self

import rich.console
import rich.progress
import rich.text
import typer

from canadiantracker import triangle
from canadiantracker.cli import console, run_log


class _Progress(rich.progress.Progress):
    """Progress bars, with the name of the current item below them."""

    current_item = ""

    def get_renderables(self) -> Iterable[rich.console.RenderableType]:
        yield self.make_tasks_table(self.tasks)
        yield rich.text.Text(self.current_item, no_wrap=True, overflow="ellipsis")


class _ScrapeProgress:
    """Show the progress of a scrape.  Use as a context manager around it.

    If stderr is a terminal, show progress bars there.

    Also print a line for each step of the scrape.  If a bar is shown on the same
    terminal, only do it when debugging.  The run log gets them all."""

    def __init__(self):
        show_bars = console.stderr.is_interactive
        self._print_lines = not show_bars or not sys.stdout.isatty()
        self._progress = _Progress(
            rich.progress.TextColumn("{task.description}"),
            # Take the width left by the other columns.
            rich.progress.BarColumn(bar_width=None),
            rich.progress.MofNCompleteColumn(),
            rich.progress.TaskProgressColumn(),
            rich.progress.TimeElapsedColumn(),
            rich.progress.TimeRemainingColumn(),
            console=console.stderr,
            expand=True,
            disable=not show_bars,
            # What is written to stdout must stay there.
            redirect_stdout=False,
        )

    def __enter__(self) -> Self:
        self._progress.start()
        return self

    def __exit__(self, *exc_info: object):
        self._progress.stop()

    def _line(self, line: str):
        run_log.transcript.debug(line)
        if self._print_lines:
            typer.echo(line)
        elif logging.getLogger().isEnabledFor(logging.DEBUG):
            console.stderr.print(line, markup=False, highlight=False, soft_wrap=True)


class ProductsProgress(_ScrapeProgress):
    """Show the progress of a scrape of the products.  Pass the `on_*` methods to
    the inventory."""

    def __init__(self, count_pages_first: bool):
        """`count_pages_first` is as given to the inventory.  If False, the total
        number of pages is not known, so show the progress in categories."""
        super().__init__()
        self._count_pages_first = count_pages_first
        self._counting_task: rich.progress.TaskID | None = None
        self._listing_task: rich.progress.TaskID | None = None

    def on_categories(self, categories: list[tuple[str, int]]):
        if self._count_pages_first:
            self._counting_task = self._progress.add_task(
                "Counting pages", total=len(categories)
            )
        else:
            self._listing_task = self._progress.add_task(
                "Listing categories", total=len(categories)
            )

        self._line(f"Listing {len(categories)} categories:")
        for name, level in categories:
            self._line(f"  {name} (level {level})")

    def on_page_count(self, name: str, num_pages: int, index: int, num_categories: int):
        self._progress.current_item = name
        if self._counting_task is not None:
            self._progress.update(self._counting_task, completed=index)
            if index == num_categories:
                # Show it before the first page is listed, which can take a
                # while.  The number of pages is given along with that page.
                self._listing_task = self._progress.add_task(
                    "Listing pages", total=None
                )

        self._line(
            f"Counting pages [{index}/{num_categories}] {name}: {num_pages} page(s)"
        )

    def on_page(self, progress: triangle.PageProgress):
        assert self._listing_task is not None
        self._progress.current_item = progress.category_name
        if self._count_pages_first:
            # The total number of pages can change while scraping.
            self._progress.update(
                self._listing_task,
                completed=progress.total_page,
                total=progress.num_total_pages,
            )
            percentage = 100 * progress.total_page // progress.num_total_pages
            total = (
                f"page {progress.total_page}/{progress.num_total_pages}, "
                f"{percentage}%"
            )
        else:
            num_done = progress.category_index - 1
            if progress.page >= progress.num_pages:
                num_done += 1

            self._progress.update(self._listing_task, completed=num_done)
            total = f"page {progress.total_page}"

        self._line(
            f"[{total}] "
            f"Category {progress.category_name} "
            f"(level {progress.category_level}, "
            f"category {progress.category_index}/{progress.num_categories}, "
            f"page {progress.page}/{progress.num_pages})"
        )

    def on_product(self, index: int, product: triangle.Product):
        self._line(f"  [{index}] {product.code} {product.name}")

    def on_skus(self, code: str, name: str):
        """Call before fetching the SKUs of a product."""
        self._progress.current_item = f"{code} {name}: fetching SKUs"
        self._line(f"    Fetching the SKUs of {code}")


class SkusProgress(_ScrapeProgress):
    """Show the progress of a scrape of the SKUs of `num_products` products."""

    def __init__(self, num_products: int):
        super().__init__()
        self._num_products = num_products
        self._task = self._progress.add_task("Fetching SKUs", total=num_products)

    def on_product(self, index: int, code: str, name: str):
        """Call before processing the product of the given index, from 1."""
        self._progress.current_item = f"{code} {name}"
        self._line(f"[{index}/{self._num_products}] {code} {name}")

    def on_product_done(self):
        self._progress.advance(self._task)


class PricesProgress(_ScrapeProgress):
    """Show the progress of a scrape of the prices of `num_skus` SKUs."""

    def __init__(self, num_skus: int):
        super().__init__()
        self._task = self._progress.add_task("Fetching prices", total=num_skus)

    def on_price(self, index: int, code: str, price: decimal.Decimal | None):
        """Call for each SKU the retailer says something about, `index` counting
        them from 1."""
        text = "no price" if price is None else f"${price:.2f}"
        self._progress.current_item = f"{code} {text}"
        self._line(f"[{index}] {code} {text}")

    def on_batch_done(self, num_skus: int):
        self._progress.advance(self._task, num_skus)
