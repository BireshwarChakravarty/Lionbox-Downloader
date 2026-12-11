"""Scan + download engine shared by the GUI and the command line."""

from __future__ import annotations

import concurrent.futures as cf
import http.client
import os
import shutil
import threading
import time
import urllib.error
from dataclasses import dataclass, field
from typing import Callable

from .box import BoxClient, BoxError, parse_shared_link
from .paths import fs_path, safe_name, unique_name
from .state import State, path_included

CHUNK = 1024 * 1024


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def human_time(seconds: float) -> str:
    if seconds == float("inf") or seconds != seconds:
        return "--"
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m {s:02d}s"


class Stopped(Exception):
    pass


@dataclass
class Progress:
    phase: str = "idle"  # idle | scanning | downloading | finished | stopped | error
    folders_scanned: int = 0
    folders_queued: int = 0
    files_found: int = 0
    bytes_found: int = 0
    total_files: int = 0
    total_bytes: int = 0
    done_files: int = 0
    done_bytes: int = 0
    failed_files: int = 0
    skipped_files: int = 0
    active: dict = field(default_factory=dict)  # file_id -> [name, bytes_done, size]
    speed: float = 0.0  # bytes/second, smoothed
    message: str = ""


class Engine:
    def __init__(
        self,
        url: str,
        dest: str,
        workers: int = 4,
        include: list[str] | None = None,
        retries: int = 8,
        log: Callable[[str], None] = print,
    ):
        self.link = parse_shared_link(url)
        self.url = url
        self.dest = os.path.abspath(os.path.expanduser(dest))
        self.workers = max(1, min(int(workers), 16))
        self.include = [p for p in (include or []) if p.strip()]
        self.retries = retries
        self._log_cb = log
        self.client = BoxClient(self.link)
        self.stop_event = threading.Event()
        self.progress = Progress()
        self.lock = threading.Lock()
        self._pause_until = 0.0  # global back-off when Box rate limits us
        self._speed_window: list[tuple[float, int]] = []
        os.makedirs(fs_path(self.dest), exist_ok=True)
        tag = self.link.shared_name[:12] + (f"-{self.link.folder_id}" if self.link.folder_id else "")
        self.state = State(os.path.join(self.dest, f".lionbox-{tag}.sqlite"))
        self._logfile = open(os.path.join(self.dest, "lionbox-download.log"), "a", encoding="utf-8")

    # ------------------------------------------------------------------ utils
    def log(self, msg: str) -> None:
        line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
        try:
            self._logfile.write(line + "\n")
            self._logfile.flush()
        except Exception:
            pass
        self._log_cb(msg)

    def stop(self) -> None:
        self.stop_event.set()

    def close(self) -> None:
        try:
            self._logfile.close()
        finally:
            self.state.close()

    def _check_stop(self):
        if self.stop_event.is_set():
            raise Stopped()

    def _sleep(self, seconds: float) -> None:
        if self.stop_event.wait(seconds):
            raise Stopped()

    def _wait_for_rate_limit(self) -> None:
        while True:
            wait = self._pause_until - time.time()
            if wait <= 0:
                return
            self._sleep(min(wait, 5))

    def _rate_limited(self, seconds: float) -> None:
        with self.lock:
            until = time.time() + seconds
            if until > self._pause_until:
                self._pause_until = until
                self.log(f"Box asked us to slow down; pausing all transfers for {int(seconds)}s")

    def _add_bytes(self, n: int) -> None:
        now = time.time()
        with self.lock:
            self.progress.done_bytes += n
            w = self._speed_window
            w.append((now, n))
            while w and now - w[0][0] > 20:
                w.pop(0)
            span = max(now - w[0][0], 1.0) if w else 1.0
            self.progress.speed = sum(b for _, b in w) / span

    # ------------------------------------------------------------------- scan
    def scan(self, rescan: bool = False) -> None:
        """Walk the whole shared folder and record every file. Resumable."""
        p = self.progress
        p.phase = "scanning"
        if self.state.get_meta("url") is None:
            self.state.set_meta("url", self.url)
        if rescan:
            self.state.reset_scan()
        if self.state.get_meta("root_id") is None:
            self.log("Connecting to Box...")
            first, _ = self.client.list_folder(self.link.folder_id)
            root_name = safe_name(first.folder_name or "Box download")
            self.state.add_root(first.folder_id, root_name)
            self.state.set_meta("root_id", first.folder_id)
            self.state.set_meta("root_name", root_name)
            if not first.allow_download:
                self.log("Warning: the owner has disabled downloads for this folder; files will be skipped.")
        elif self.state.get_meta("scan_complete") == "1":
            self.log("Using the saved folder list (tick 'Re-check Box' or use --rescan to look for new files).")
            self._refresh_found()
            return

        pending = self.state.unscanned_folders()
        self._refresh_found()
        self.log(f"Scanning folders ({len(pending)} to list)...")
        queued = {fid for fid, _ in pending}
        p.folders_queued = len(queued)
        threads = min(self.workers * 2, 8)
        with cf.ThreadPoolExecutor(max_workers=threads) as pool:
            futures = {pool.submit(self._scan_one, fid, path): fid for fid, path in pending}
            while futures:
                done, _ = cf.wait(futures, timeout=1, return_when=cf.FIRST_COMPLETED)
                if self.stop_event.is_set():
                    for f in futures:
                        f.cancel()
                    raise Stopped()
                for fut in done:
                    futures.pop(fut)
                    children = fut.result()
                    p.folders_scanned += 1
                    for cid, cpath in children:
                        if cid not in queued:
                            queued.add(cid)
                            p.folders_queued += 1
                            futures[pool.submit(self._scan_one, cid, cpath)] = cid
        failed = self.state.failed_folders()
        if failed:
            for path, err in failed[:20]:
                self.log(f"Could not list folder {path}: {err}")
            self.log(f"{len(failed)} folder(s) could not be listed; run again to retry them.")
        else:
            self.state.set_meta("scan_complete", 1)
        self._refresh_found()
        self.log(f"Scan finished: {p.files_found:,} files, {human_size(p.bytes_found)}.")

    def _scan_one(self, folder_id: int, rel_path: str) -> list[tuple[int, str]]:
        if self.stop_event.is_set():
            return []
        try:
            self._wait_for_rate_limit()
            _, items = self.client.list_folder(folder_id)
        except Stopped:
            return []
        except BoxError as e:
            if e.retry_after:
                self._rate_limited(e.retry_after)
            self.state.folder_error(folder_id, str(e))
            return []
        existing = self.state.child_names(folder_id)
        taken = {n.lower() for n in existing.values()}
        folders, files = [], []
        for it in sorted(items, key=lambda i: (i.type, i.id)):
            name = existing.get((it.type, it.id)) or unique_name(safe_name(it.name), it.id, taken)
            child = f"{rel_path}/{name}"
            if it.type == "folder":
                folders.append((it.id, child))
            else:
                files.append((it.id, child, it.size, it.modified, it.can_download))
        self.state.save_folder_listing(folder_id, folders, files)
        with self.lock:
            self.progress.files_found += len(files)
            self.progress.bytes_found += sum(f[2] for f in files)
        return folders

    def _refresh_found(self) -> None:
        t = self.state.totals()
        self.progress.files_found = sum(v[0] for v in t.values())
        self.progress.bytes_found = sum(v[1] for v in t.values())

    # --------------------------------------------------------------- download
    def download(self) -> bool:
        """Download everything not yet on disk. Returns True when nothing is left."""
        p = self.progress
        p.phase = "downloading"
        totals = self.state.totals(self.include)
        p.total_files = sum(v[0] for k, v in totals.items() if k != "blocked")
        p.total_bytes = sum(v[1] for k, v in totals.items() if k != "blocked")
        p.done_files = totals.get("done", [0, 0])[0]
        p.done_bytes = totals.get("done", [0, 0])[1]
        p.failed_files = 0
        blocked = totals.get("blocked", [0, 0])[0]
        if blocked:
            self.log(f"{blocked} file(s) have downloads disabled by the owner and will be skipped.")

        todo = [f for f in self.state.files_to_download() if not self.include or path_included(f[1], self.include)]
        remaining = sum(f[2] for f in todo)
        if not todo:
            self.log("Everything is already downloaded.")
            p.phase = "finished"
            return True
        free = shutil.disk_usage(fs_path(self.dest)).free
        self.log(f"{len(todo):,} files to download ({human_size(remaining)}); free disk space {human_size(free)}.")
        if free < remaining:
            self.log(
                "WARNING: not enough free disk space for everything. Free up space or pick fewer folders; "
                "the download will stop when the disk is full and can be resumed later."
            )

        it = iter(todo)
        it_lock = threading.Lock()

        def worker():
            while not self.stop_event.is_set():
                with it_lock:
                    job = next(it, None)
                if job is None:
                    return
                self._download_one(*job)

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(self.workers)]
        for t in threads:
            t.start()
        for t in threads:
            while t.is_alive():
                t.join(0.5)
        if self.stop_event.is_set():
            raise Stopped()
        left = self.state.files_to_download()
        if self.include:
            left = [f for f in left if path_included(f[1], self.include)]
        p.phase = "finished"
        if left:
            self.log(f"Finished with {len(left)} file(s) still failing. Press Start again to retry them.")
            return False
        self.log("All files downloaded.")
        return True

    def _download_one(self, file_id: int, rel_path: str, size: int, modified: int) -> None:
        final = os.path.join(self.dest, *rel_path.split("/"))
        part = final + ".part"
        p = self.progress
        name = rel_path.rsplit("/", 1)[-1]

        # Already on disk (from an earlier run or a manual download in the same place)?
        try:
            if os.path.getsize(fs_path(final)) == size:
                self.state.mark_file(file_id, "done")
                with self.lock:
                    p.done_files += 1
                    p.skipped_files += 1
                    p.done_bytes += size
                return
        except OSError:
            pass

        os.makedirs(fs_path(os.path.dirname(final)), exist_ok=True)
        delay = 5.0
        last_error = ""
        counted = 0  # bytes of this file already added to progress.done_bytes
        with self.lock:
            p.active[file_id] = [name, 0, size]
        try:
            for attempt in range(self.retries + 1):
                self._check_stop()
                self._wait_for_rate_limit()
                try:
                    counted, total = self._transfer(file_id, part, size, counted)
                    actual = self._part_size(part)
                    if total is not None and actual != total:
                        raise BoxError(f"incomplete file: expected {total} bytes, got {actual}")
                    if total is not None and total != size:
                        self.log(f"Note: {name} is {human_size(total)} on the server (listing said {human_size(size)})")
                    os.replace(fs_path(part), fs_path(final))
                    if modified:
                        try:
                            os.utime(fs_path(final), (modified, modified))
                        except OSError:
                            pass
                    self.state.mark_file(file_id, "done", size=actual)
                    with self.lock:
                        p.done_files += 1
                    return
                except Stopped:
                    raise
                except BoxError as e:
                    last_error = str(e)
                    counted = self._part_size(part)
                    if not e.retryable:
                        break
                    if e.retry_after:
                        self._rate_limited(e.retry_after)
                except OSError as e:
                    last_error = f"{type(e).__name__}: {e}"
                    counted = self._part_size(part)
                    if getattr(e, "errno", None) == 28:  # ENOSPC
                        self.log("Disk is full. Stopping; free up space and press Start to continue.")
                        self.stop()
                        raise Stopped()
                if attempt < self.retries:
                    if attempt >= 1:
                        self.log(f"Retrying {name} in {int(delay)}s ({last_error})")
                    self._sleep(delay)
                    delay = min(delay * 2, 300)
            self.state.mark_file(file_id, "failed", last_error)
            with self.lock:
                p.failed_files += 1
            self.log(f"FAILED {rel_path}: {last_error}")
        except Stopped:
            pass
        finally:
            with self.lock:
                p.active.pop(file_id, None)

    @staticmethod
    def _part_size(part: str) -> int:
        try:
            return os.path.getsize(fs_path(part))
        except OSError:
            return 0

    @staticmethod
    def _server_total(resp, status: int, offset: int) -> int | None:
        if status == 206:
            cr = resp.headers.get("Content-Range", "")
            if "/" in cr and cr.rsplit("/", 1)[1].strip().isdigit():
                return int(cr.rsplit("/", 1)[1])
        length = resp.headers.get("Content-Length")
        if length and length.isdigit():
            return int(length) + (offset if status == 206 else 0)
        return None

    def _transfer(self, file_id: int, part: str, size: int, counted: int) -> tuple[int, int | None]:
        """Stream the file into `part`, resuming from its current length.

        Returns (bytes now counted in progress, total size according to the server or None).
        """
        offset = self._part_size(part)
        if size and offset > size:
            os.remove(fs_path(part))
            offset = 0
        # Bytes already on disk from an earlier run count as progress too.
        if offset != counted:
            self._add_bytes(offset - counted)
            counted = offset
        if size and offset == size:
            return counted, size
        try:
            resp, status = self.client.open_download(file_id, offset)
        except urllib.error.HTTPError as e:  # 416: resume point not valid
            if e.code == 416 and size and offset == size:
                return counted, size
            if os.path.exists(fs_path(part)):
                os.remove(fs_path(part))
            self._add_bytes(-counted)
            raise BoxError(f"server rejected resume point (HTTP {e.code}); restarting file") from e
        with resp:
            if resp.headers.get_content_type() == "text/html" and not part.lower().endswith((".htm.part", ".html.part")):
                # Box sent a web page (error / "try later" notice) instead of the file: don't write it to disk.
                raise BoxError("Box returned a web page instead of the file (temporary error)")
            if status == 200 and offset:
                # Server ignored the Range request and is sending the whole file: start over.
                self._add_bytes(-counted)
                counted = offset = 0
            total = self._server_total(resp, status, offset)
            with self.lock:
                a = self.progress.active.get(file_id)
                if a:
                    a[1] = offset
                    if total:
                        a[2] = total
            with open(fs_path(part), "ab" if offset else "wb") as fh:
                while True:
                    if self.stop_event.is_set():
                        raise Stopped()
                    try:
                        chunk = resp.read(CHUNK)
                    except (OSError, ValueError, http.client.HTTPException) as e:
                        raise BoxError(f"connection dropped: {e!r}") from e
                    if not chunk:
                        break
                    fh.write(chunk)
                    offset += len(chunk)
                    counted += len(chunk)
                    self._add_bytes(len(chunk))
                    with self.lock:
                        a = self.progress.active.get(file_id)
                        if a:
                            a[1] = offset
        return counted, total

    # ------------------------------------------------------------------- run
    def run(self, rescan: bool = False) -> bool:
        """Scan (if needed) then download. Returns True when everything selected is on disk."""
        try:
            self.scan(rescan=rescan)
            return self.download()
        except Stopped:
            self.progress.phase = "stopped"
            self.log("Paused. Progress is saved; press Start (or run the same command) to continue.")
            return False
        except BoxError as e:
            self.progress.phase = "error"
            self.progress.message = str(e)
            self.log(f"Error: {e}")
            return False

    def write_failed_report(self) -> str | None:
        rows = self.state.failed_files()
        if not rows:
            return None
        path = os.path.join(self.dest, "lionbox-failed-files.txt")
        with open(path, "w", encoding="utf-8") as fh:
            for rel, err in rows:
                fh.write(f"{rel}\t{err}\n")
        return path
