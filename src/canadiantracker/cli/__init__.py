"""The `ct` command."""

import pathlib
from typing import Annotated, Literal

import typer
import typer.core

from canadiantracker import fetch
from canadiantracker.cli import (
    api,
    console,
    db,
    init,
    price_history,
    prune_samples,
    scrape,
    serve,
    upgrade,
    utils,
)

_DEFAULT_CHROMIUM_PROFILE = pathlib.Path("chromium-profile")


class _Group(typer.core.TyperGroup):
    def invoke(self, ctx: typer.Context) -> object:
        try:
            return super().invoke(ctx)
        except fetch.FetchError as e:
            utils.fail(str(e))


cli = typer.Typer(
    cls=_Group,
    no_args_is_help=True,
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
)


@cli.callback()
def main(
    context: typer.Context,
    debug: Annotated[
        bool, typer.Option("-d", "--debug", help="Set logging level to DEBUG")
    ] = False,
    log_file: Annotated[
        str | None, typer.Option(metavar="PATH", help="Log file path")
    ] = None,
    fetch_backend: Annotated[
        Literal["curl", "chromium"],
        typer.Option(
            envvar="CT_FETCH_BACKEND", help="How to send requests to the retailer"
        ),
    ] = "curl",
    chromium_profile: Annotated[
        pathlib.Path,
        typer.Option(
            file_okay=False,
            envvar="CT_CHROMIUM_PROFILE",
            help="Chromium profile directory",
        ),
    ] = _DEFAULT_CHROMIUM_PROFILE,
    request_interval: Annotated[
        float,
        typer.Option(
            min=0,
            metavar="SECONDS",
            envvar="CT_REQUEST_INTERVAL",
            help="Average time between the starts of two requests to the retailer, "
            "varied at random (0: no limit)",
        ),
    ] = fetch.DEFAULT_REQUEST_INTERVAL,
    run_log: Annotated[
        bool,
        typer.Option(
            "--run-log/--no-run-log",
            envvar="CT_RUN_LOG",
            help="Whether the scrapes record a detailed log of their run, in a "
            'directory next to the database, named after it with ".logs" appended',
        ),
    ] = True,
):
    """
    CanadianTracker tracks the inventory and prices of your favorite canadian
    retailer using the internal API that powers canadiantire.ca.

    Use --help on any of the commands for more information on their role and options.
    """
    console.configure_logging(debug, log_file)
    context.obj = utils.FetchOptions(
        backend=fetch_backend,
        chromium_profile=str(chromium_profile),
        request_interval=request_interval,
        run_log=run_log,
    )


cli.add_typer(api.cli, name="api", short_help="explore the retailer's API")
cli.add_typer(db.cli, name="db", short_help="show the contents of the database")
cli.add_typer(scrape.cli, name="scrape", short_help="fetch data from the retailer")
cli.command(name="init", short_help="create an empty database")(init.init)
cli.command(name="upgrade", short_help="upgrade the database schema")(upgrade.upgrade)
cli.command(name="price-history", short_help="print price history for a SKU")(
    price_history.price_history
)
cli.command(name="prune-samples", short_help="prune redundant samples")(
    prune_samples.prune_samples
)
cli.command(name="serve", short_help="serve the web UI and REST API")(serve.serve)
