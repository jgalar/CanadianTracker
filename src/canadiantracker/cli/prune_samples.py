import signal
from types import FrameType

import click

from canadiantracker import storage
from canadiantracker.cli import utils


@click.command(name="prune-samples", short_help="prune redundant samples")
@click.option(
    "--db-path",
    required=True,
    type=click.Path(),
    metavar="PATH",
    help="Path to sqlite db instance",
)
def prune_samples(db_path: str):
    """
    Delete the samples that don't correspond to a price change.
    """
    repository = utils.get_product_repository_from_sqlite_file_auto_upgrade(db_path)
    n_deleted = 0
    should_quit = False

    # Handle ctrl-C gracefully to avoid aborting (and rolling back) the changes
    # we have so far.
    def handle_sigint(signo: int, frame: FrameType | None):
        nonlocal should_quit
        should_quit = True

    signal.signal(signal.SIGINT, handle_sigint)

    def show_item(item: storage._StorageProductSample | None) -> str:
        return f"Deleted: {n_deleted}"

    with click.progressbar(
        repository.samples,
        repository.samples.count(),
        show_eta=False,
        show_pos=True,
        show_percent=True,
        item_show_func=show_item,
        update_min_steps=10000,
    ) as samples:
        # We need to flush periodically to avoid Python (SQLAlchemy) memory
        # usage to grow too much.  Flush at that many deletions.
        flush_batch_size = 10000

        # The goal is to keep each sample that is the start of a price interval
        # as well as the very last sample.
        #
        # Keep the last sample seen for each SKU index in `lastSamples`.  The
        # bool indicates if this sample is the start of a price interval.  So
        # basically, True if we should not delete that sample.  Samples are only
        # deleted when they are pushed out by a more recent sample, thus we
        # don't delete the very last sample for each SKU index.
        last_samples: dict[int, tuple[storage._StorageProductSample, bool]] = dict()

        for sample in samples:
            last_sample_tuple = last_samples.get(sample.sku_index)
            if last_sample_tuple is None:
                last_samples[sample.sku_index] = (sample, True)
            else:
                last_sample, last_is_interval_start = last_sample_tuple

                assert sample.sample_time > last_sample.sample_time

                if not last_is_interval_start:
                    repository.delete_sample(last_sample)
                    n_deleted += 1

                    if n_deleted % flush_batch_size == 0:
                        repository.flush()

                is_interval_start = last_sample.price != sample.price
                last_samples[sample.sku_index] = (sample, is_interval_start)

            if should_quit:
                repository.flush()
                raise KeyboardInterrupt

        repository.vacuum()
