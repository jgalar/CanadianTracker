"""Detailed logs of the runs of the commands, to find out later what happened."""

from __future__ import annotations

import contextlib
import logging
import os
import shlex
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import typer
import typer.core

from canadiantracker import fetch

logger = logging.getLogger(__name__)

# What only goes to the run log, such as what a command prints.
transcript = logging.getLogger("canadiantracker.transcript")
transcript.propagate = False
# Without a run log, discard these messages.
transcript.addHandler(logging.NullHandler())

# Days during which the logs are kept.
RETENTION_DAYS = 30

_SUFFIX = ".ct.log"


def echo(line: str = ""):
    """Print a line of the output of a command, and record it in the run log."""
    typer.echo(line)
    transcript.info(line)


def directory(db_path: str) -> Path:
    """The directory holding the logs of the runs on a database."""
    return Path(os.path.realpath(db_path) + ".logs")


def _delete_old_logs(log_dir: Path):
    cutoff = time.time() - RETENTION_DAYS * 24 * 3600
    for path in log_dir.glob(f"*{_SUFFIX}"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError as e:
            logger.warning(f"Failed to delete the old log {path}: {e}")


@contextlib.contextmanager
def _recording(path: Path) -> Iterator[None]:
    """Record in `path` all that the program logs during the block."""
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    package = logging.getLogger("canadiantracker")
    levels = [(log, log.level) for log in (package, transcript)]
    for log, _ in levels:
        log.addHandler(handler)
        # Whatever the level of the messages shown on the terminal.
        log.setLevel(logging.DEBUG)

    try:
        yield
    finally:
        for log, level in levels:
            log.removeHandler(handler)
            log.setLevel(level)

        handler.close()


def start(context: typer.Context, db_path: str, name: str):
    """Start the log of a run of the command `name` on the database at `db_path`.
    It is closed when the command finishes.

    Call it first, for what happens until then to be recorded."""
    # Opening the database reports it as missing.
    if not os.path.isfile(db_path):
        return

    log_dir = directory(db_path)
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    path = log_dir / f"{stamp}_{name}_{os.getpid()}{_SUFFIX}"
    try:
        log_dir.mkdir(exist_ok=True)
        _delete_old_logs(log_dir)
        context.with_resource(_recording(path))
    except OSError as e:
        # Not a reason to give up on the command.
        logger.warning(f"Failed to create the log {path}: {e}")
        return

    transcript.info(f"Command line: {shlex.join(sys.argv)}")
    transcript.info(f"Working directory: {os.getcwd()}")
    transcript.info(f"Options: {context.params}")
    root = context.find_root()
    transcript.info(f"Global options: {root.params}")
    logger.info(f"Logging to {path}")


class LoggedCommand(typer.core.TyperCommand):
    """A command recording how it ends in its run log, if it started one."""

    def invoke(self, ctx: typer.Context) -> object:
        try:
            result = super().invoke(ctx)
        except typer.Exit as e:
            transcript.info(f"Command ended with exit status {e.exit_code}")
            raise
        except KeyboardInterrupt:
            transcript.error("Command interrupted")
            raise
        except fetch.FetchError as e:
            transcript.error(f"Command failed: {e}")
            raise
        except BaseException:
            transcript.exception("Command failed")
            raise

        transcript.info("Command ended successfully")
        return result
