"""The terminal output of the `ct` command."""

import logging

import rich.console
import rich.logging

# Console for what is not the result of a command, such as the logs.  Share it
# with any live display (progress bar, spinner), so that the messages printed
# while one is shown don't garble it.
stderr = rich.console.Console(stderr=True)


# Console for the results of a command, when formatted using Rich.
stdout = rich.console.Console()


def configure_logging(debug: bool, log_file: str | None):
    """Send the logs to `log_file` if given, to stderr otherwise.

    They are formatted using Rich only on a terminal: elsewhere, keep one line
    per message, without wrapping."""
    level = logging.DEBUG if debug else logging.INFO
    if not debug:
        # The database upgrades log the migrations in a more concise way.
        logging.getLogger("alembic").setLevel(logging.WARNING)

    if log_file is None and stderr.is_terminal:
        logging.basicConfig(
            level=level,
            format="%(message)s",
            datefmt="[%X]",
            handlers=[rich.logging.RichHandler(console=stderr)],
        )
    else:
        logging.basicConfig(level=level, filename=log_file)
