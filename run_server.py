"""PyInstaller entry point for the Master Deck local server."""

import os

from masterdeck.server import main


if __name__ == "__main__":
    os.environ.setdefault("MASTERDECK_OPEN", "1")
    main()
