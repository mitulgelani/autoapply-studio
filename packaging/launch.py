"""Entry point for the PyInstaller build. Everything else runs `python -m packages.ui`."""
import sys

from packages.ui.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
