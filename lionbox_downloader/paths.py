"""Filename handling that is safe on Windows, macOS and Linux alike.

The same rules are applied on every OS so the downloaded tree looks identical
on every team member's machine.
"""

from __future__ import annotations

import os
import re
import sys

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
MAX_NAME = 200  # stay well under the 255-byte limit of most filesystems


def safe_name(name: str) -> str:
    name = _BAD_CHARS.sub("_", name).strip()
    name = name.rstrip(". ")  # Windows silently drops trailing dots/spaces
    if not name:
        name = "_"
    stem, dot, ext = name.partition(".")
    if stem.upper() in _RESERVED:
        name = "_" + name
    if len(name.encode("utf-8")) > MAX_NAME:
        root, ext = os.path.splitext(name)
        ext = ext[:20]
        budget = MAX_NAME - len(ext.encode("utf-8"))
        root = root.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip(". ")
        name = root + ext
    return name


def unique_name(name: str, item_id: int, taken: set[str]) -> str:
    """Avoid collisions (incl. case-insensitive ones on Windows/macOS)."""
    candidate = name
    if candidate.lower() in taken:
        root, ext = os.path.splitext(name)
        candidate = f"{root} ({item_id}){ext}"
    taken.add(candidate.lower())
    return candidate


def fs_path(path: str) -> str:
    """Return a path usable with the OS file APIs, handling Windows' 260-char limit."""
    if sys.platform == "win32":
        path = os.path.abspath(path)
        if len(path) >= 240 and not path.startswith("\\\\?\\"):
            if path.startswith("\\\\"):
                return "\\\\?\\UNC\\" + path[2:]
            return "\\\\?\\" + path
    return path
