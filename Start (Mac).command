#!/bin/bash
# Double-click to open Lionbox Downloader using Python 3.
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then
  exec python3 start.py "$@"
fi
echo "Python 3 is not installed. Install it from https://www.python.org/downloads/macos/"
echo "or use the ready-made Lionbox Downloader app instead."
read -r -p "Press Enter to close."
