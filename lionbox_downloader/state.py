"""Persistent download state (SQLite, standard library only).

Everything the tool learns is saved as it goes, so closing the app, losing
Wi-Fi or rebooting never costs more than the file chunk that was in flight.
"""

from __future__ import annotations

import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS folders (
    id INTEGER PRIMARY KEY,
    parent_id INTEGER,
    rel_path TEXT NOT NULL,
    scanned INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    folder_id INTEGER NOT NULL,
    rel_path TEXT NOT NULL,
    size INTEGER NOT NULL,
    modified INTEGER NOT NULL DEFAULT 0,
    can_download INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending | done | failed | blocked
    error TEXT,
    updated REAL
);
CREATE INDEX IF NOT EXISTS files_status ON files(status);
CREATE INDEX IF NOT EXISTS files_folder ON files(folder_id);
CREATE INDEX IF NOT EXISTS folders_parent ON folders(parent_id);
"""


class State:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)

    def close(self):
        with self.lock:
            self.db.close()

    # ----------------------------------------------------------------- meta
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(value)))

    # -------------------------------------------------------------- folders
    def add_root(self, folder_id: int, rel_path: str) -> None:
        with self.lock:
            self.db.execute(
                "INSERT OR IGNORE INTO folders(id, parent_id, rel_path) VALUES(?, NULL, ?)", (folder_id, rel_path)
            )

    def unscanned_folders(self) -> list[tuple[int, str]]:
        with self.lock:
            return self.db.execute("SELECT id, rel_path FROM folders WHERE scanned=0 ORDER BY rel_path").fetchall()

    def reset_scan(self) -> None:
        with self.lock:
            self.db.execute("UPDATE folders SET scanned=0, error=NULL")
            self.set_meta("scan_complete", 0)

    def child_names(self, folder_id: int) -> dict[tuple[str, int], str]:
        """Existing on-disk names of a folder's children, keyed by (type, id)."""
        out: dict[tuple[str, int], str] = {}
        with self.lock:
            for cid, path in self.db.execute("SELECT id, rel_path FROM folders WHERE parent_id=?", (folder_id,)):
                out[("folder", cid)] = path.rsplit("/", 1)[-1]
            for fid, path in self.db.execute("SELECT id, rel_path FROM files WHERE folder_id=?", (folder_id,)):
                out[("file", fid)] = path.rsplit("/", 1)[-1]
        return out

    def save_folder_listing(self, folder_id: int, folders: list[tuple[int, str]], files: list[tuple]) -> None:
        """folders: [(id, rel_path)], files: [(id, rel_path, size, modified, can_download)]."""
        now = time.time()
        with self.lock:
            self.db.execute("BEGIN")
            try:
                for cid, path in folders:
                    self.db.execute(
                        "INSERT OR IGNORE INTO folders(id, parent_id, rel_path) VALUES(?, ?, ?)",
                        (cid, folder_id, path),
                    )
                for fid, path, size, modified, can_dl in files:
                    row = self.db.execute("SELECT size, modified, status FROM files WHERE id=?", (fid,)).fetchone()
                    if row is None:
                        self.db.execute(
                            "INSERT INTO files(id, folder_id, rel_path, size, modified, can_download, status, updated)"
                            " VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                            (fid, folder_id, path, size, modified, int(can_dl), "pending" if can_dl else "blocked", now),
                        )
                    else:
                        changed = row[0] != size or row[1] != modified
                        status = row[2]
                        if not can_dl:
                            status = "blocked"
                        elif changed or status == "blocked":
                            status = "pending"
                        self.db.execute(
                            "UPDATE files SET size=?, modified=?, can_download=?, status=?, updated=? WHERE id=?",
                            (size, modified, int(can_dl), status, now, fid),
                        )
                self.db.execute("UPDATE folders SET scanned=1, error=NULL WHERE id=?", (folder_id,))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    def folder_error(self, folder_id: int, error: str) -> None:
        with self.lock:
            self.db.execute("UPDATE folders SET error=? WHERE id=?", (error, folder_id))

    def failed_folders(self) -> list[tuple[str, str]]:
        with self.lock:
            return self.db.execute(
                "SELECT rel_path, error FROM folders WHERE scanned=0 AND error IS NOT NULL"
            ).fetchall()

    def top_level_folders(self) -> list[tuple[str, int, int]]:
        """[(name, file_count, bytes)] for each top-level folder (plus loose files as '')."""
        with self.lock:
            rows = self.db.execute("SELECT rel_path, size FROM files").fetchall()
        agg: dict[str, list[int]] = {}
        for path, size in rows:
            parts = path.split("/")
            key = parts[1] if len(parts) > 2 else ""
            a = agg.setdefault(key, [0, 0])
            a[0] += 1
            a[1] += size
        return sorted(((k, v[0], v[1]) for k, v in agg.items()), key=lambda r: (r[0] == "", r[0].lower()))

    # ---------------------------------------------------------------- files
    def files_to_download(self) -> list[tuple[int, str, int, int]]:
        with self.lock:
            return self.db.execute(
                "SELECT id, rel_path, size, modified FROM files WHERE status IN ('pending', 'failed') ORDER BY rel_path"
            ).fetchall()

    def mark_file(self, file_id: int, status: str, error: str | None = None, size: int | None = None) -> None:
        with self.lock:
            if size is None:
                self.db.execute(
                    "UPDATE files SET status=?, error=?, updated=? WHERE id=?", (status, error, time.time(), file_id)
                )
            else:
                self.db.execute(
                    "UPDATE files SET status=?, error=?, size=?, updated=? WHERE id=?",
                    (status, error, size, time.time(), file_id),
                )

    def totals(self, include: list[str] | None = None) -> dict[str, list[int]]:
        """{status: [count, bytes]} restricted to the include filter."""
        with self.lock:
            rows = self.db.execute("SELECT rel_path, size, status FROM files").fetchall()
        out: dict[str, list[int]] = {}
        for path, size, status in rows:
            if include and not path_included(path, include):
                continue
            t = out.setdefault(status, [0, 0])
            t[0] += 1
            t[1] += size
        return out

    def failed_files(self) -> list[tuple[str, str]]:
        with self.lock:
            return self.db.execute(
                "SELECT rel_path, COALESCE(error, '') FROM files WHERE status IN ('failed', 'blocked') ORDER BY rel_path"
            ).fetchall()


def path_included(rel_path: str, include: list[str]) -> bool:
    """`include` holds paths relative to the shared folder, e.g. 'REMCL' or 'Reports/Monthly report'."""
    inner = rel_path.split("/", 1)[1] if "/" in rel_path else rel_path  # drop the root folder name
    low = inner.lower()
    for p in include:
        p = p.strip("/").lower()
        if p in ("", "."):  # "." = the loose files directly inside the shared folder
            if "/" not in inner:
                return True
        elif low == p or low.startswith(p + "/"):
            return True
    return False
