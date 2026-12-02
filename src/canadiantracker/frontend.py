"""Location of the built web frontend."""

from pathlib import Path

# Written by "npm run build" in the "web" directory.
DIST_DIR = Path(__file__).parent / "web" / "dist"


def is_built() -> bool:
    return (DIST_DIR / "index.html").is_file()
