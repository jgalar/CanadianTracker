import logging
import shlex
import tempfile
from typing import Annotated

import typer
import uvicorn

from canadiantracker.cli import utils


def serve(
    db_path: utils.DbPathOption,
    host: Annotated[str, typer.Option(help="HTTP server listen interface")] = (
        "127.0.0.1"
    ),
    port: Annotated[int, typer.Option(help="HTTP server listen port")] = 5000,
    reload: Annotated[
        bool, typer.Option("--reload/--no-reload", help="Enable auto-reload")
    ] = False,
):
    """
    Serve the web UI and REST API on an HTTP server
    """
    with tempfile.NamedTemporaryFile(
        prefix="ct-serve-", suffix=".env", mode="w"
    ) as env_file:
        debug = logging.root.level == logging.DEBUG

        db_path = shlex.quote(db_path)
        print(f"CTSERVER_SERVE_DB_PATH={db_path}", file=env_file)
        env_file.flush()

        uvicorn.run(
            "canadiantracker.http:app",
            host=host,
            port=port,
            log_level="debug" if debug else "info",
            reload=reload,
            env_file=env_file.name,
        )
