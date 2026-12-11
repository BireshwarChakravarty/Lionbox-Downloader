#!/usr/bin/env python3
"""Launcher: double-click (or `python start.py`) to open the app,
or pass a link to use it from the command line. Run with --help for options."""

import sys

from lionbox_downloader.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
