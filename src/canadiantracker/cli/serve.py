import logging
import shlex
import tempfile
from typing import Annotated

import typer
import uvicorn

from canadiantracker import frontend
from canadiantracker.cli import utils


def serve(
    db_path: utils.DbPathOption = utils.DEFAULT_DB_PATH,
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
    # Report a missing or outdated database now, not on the first request.
    utils.get_product_repository_from_sqlite_file_check_version(db_path)

    if not frontend.is_built():
        utils.fail(
            f"The web frontend is not built.  Build it with:\n\n"
            f"  cd {frontend.DIST_DIR.parent}\n"
            f"  npm install\n"
            f"  npm run build"
        )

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
