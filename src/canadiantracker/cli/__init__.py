"""The `ct` command."""

import logging

import click

from canadiantracker import fetch
from canadiantracker.cli import api, price_history, prune_samples, scrape, serve, utils


class _Group(click.Group):
    def invoke(self, ctx: click.Context) -> object:
        try:
            return super().invoke(ctx)
        except fetch.FetchError as e:
            raise click.ClickException(str(e)) from e


@click.group(cls=_Group)
@click.option("-d", "--debug", is_flag=True, help="Set logging level to DEBUG")
@click.option("--log-file", metavar="PATH", help="Log file path")
@click.option(
    "--fetch-backend",
    type=click.Choice(["curl", "chromium"]),
    default="curl",
    show_default=True,
    envvar="CT_FETCH_BACKEND",
    show_envvar=True,
    help="How to send requests to the retailer",
)
@click.option(
    "--chromium-profile",
    type=click.Path(file_okay=False),
    default="chromium-profile",
    show_default=True,
    envvar="CT_CHROMIUM_PROFILE",
    show_envvar=True,
    help="Chromium profile directory",
)
@click.pass_context
def cli(
    context: click.Context,
    debug: bool,
    log_file: str | None,
    fetch_backend: str,
    chromium_profile: str,
):
    """
    CanadianTracker tracks the inventory and prices of your favorite canadian
    retailer using the internal API that powers canadiantire.ca.

    Use --help on any of the commands for more information on their role and options.
    """
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO, filename=log_file
    )
    context.obj = utils.FetchOptions(
        backend=fetch_backend,
        chromium_profile=chromium_profile,
    )


cli.add_command(api.cli)
cli.add_command(scrape.cli)
cli.add_command(price_history.price_history)
cli.add_command(prune_samples.prune_samples)
cli.add_command(serve.serve)
