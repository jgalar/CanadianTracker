"""The `ct` command."""

import logging

import click

from canadiantracker.cli import api, price_history, prune_samples, scrape, serve


@click.group()
@click.option("-d", "--debug", is_flag=True, help="Set logging level to DEBUG")
@click.option("--log-file", metavar="PATH", help="Log file path")
def cli(debug: bool, log_file: str | None):
    """
    CanadianTracker tracks the inventory and prices of your favorite canadian
    retailer using the internal API that powers canadiantire.ca.

    Use --help on any of the commands for more information on their role and options.
    """
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO, filename=log_file
    )


cli.add_command(api.cli)
cli.add_command(scrape.cli)
cli.add_command(price_history.price_history)
cli.add_command(prune_samples.prune_samples)
cli.add_command(serve.serve)
