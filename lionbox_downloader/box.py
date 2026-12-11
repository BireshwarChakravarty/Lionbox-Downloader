"""Minimal client for Box shared links (works with enterprise subdomains such as lion.app.box.com).

Uses only the public, unauthenticated endpoints that the Box web UI itself uses:
  * folder listing pages:  https://<host>/s/<shared_name>/folder/<id>?page=N
  * single-file download:  https://<host>/index.php?rm=box_download_shared_file&shared_name=..&file_id=f_<id>

It never logs in and never gets around Box permissions: if the owner turned
downloads off for an item, the item is reported as not downloadable.
"""

from __future__ import annotations

import concurrent.futures as cf
import http.client
import http.cookiejar
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 LionboxDownloader/1.0"
)

_STREAM_MARKER = "Box.postStreamData = "
_FOLDER_KEY = "/app-api/enduserapp/shared-folder"


class BoxError(Exception):
    """A problem talking to Box. `retryable` says whether trying again may help."""

    def __init__(self, message: str, retryable: bool = True, retry_after: float | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass
class SharedLink:
    host: str  # e.g. lion.app.box.com
    shared_name: str  # the token after /s/
    folder_id: int | None  # sub-folder the link points into, if any

    @property
    def base(self) -> str:
        return f"https://{self.host}/s/{self.shared_name}"


def parse_shared_link(url: str) -> SharedLink:
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlparse(url)
    host = parts.netloc.lower()
    if not host.endswith("box.com"):
        raise ValueError("That does not look like a Box link (expected ...box.com/s/...).")
    m = re.search(r"/s/([A-Za-z0-9]+)(?:/folder/(\d+))?", parts.path)
    if not m:
        raise ValueError("Could not find the shared-link code (the part after /s/) in the URL.")
    folder_id = int(m.group(2)) if m.group(2) else None
    return SharedLink(host=host, shared_name=m.group(1), folder_id=folder_id)


@dataclass
class Item:
    type: str  # "folder" or "file"
    id: int
    name: str
    size: int
    modified: int  # unix seconds
    can_download: bool


@dataclass
class FolderPage:
    folder_id: int
    folder_name: str
    page: int
    page_count: int
    allow_download: bool
    items: list[Item]


def _ssl_context() -> ssl.SSLContext:
    # Prefer certifi when present (python.org builds on macOS ship without system CAs wired up).
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _retry_after(headers) -> float | None:
    value = headers.get("Retry-After") if headers else None
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


class BoxClient:
    def __init__(self, link: SharedLink, timeout: float = 60.0, listing_concurrency: int = 8):
        self.link = link
        self.timeout = timeout
        # Caps simultaneous folder-listing requests across all threads (be polite to Box).
        self.listing_slots = threading.Semaphore(listing_concurrency)
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies),
            urllib.request.HTTPSHandler(context=_ssl_context()),
        )

    # ------------------------------------------------------------------ helpers
    def _open(self, url: str, headers: dict | None = None):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
        try:
            return self.opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            code = e.code
            if code == 416:
                raise
            retryable = code in (408, 409, 425, 429) or code >= 500
            msg = f"HTTP {code} from Box"
            if code == 429:
                msg = "Box is rate limiting us (HTTP 429)"
            elif code in (401, 403):
                msg = f"Access denied by Box (HTTP {code}): the link may have expired or downloads were disabled"
            elif code == 404:
                msg = "Not found on Box (HTTP 404): it may have been moved or deleted"
            raise BoxError(msg, retryable=retryable, retry_after=_retry_after(e.headers)) from e
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise BoxError(
                    "SSL certificate check failed. On macOS run 'Install Certificates.command' "
                    "from your Python folder, or use the standalone app.",
                    retryable=False,
                ) from e
            raise BoxError(f"Network error: {reason}") from e

    # ------------------------------------------------------------------ listing
    def root_folder_id(self) -> int:
        if self.link.folder_id:
            return self.link.folder_id
        return self.list_folder_page(None, 1).folder_id

    def list_folder_page(self, folder_id: int | None, page: int) -> FolderPage:
        url = self.link.base if folder_id is None else f"{self.link.base}/folder/{folder_id}"
        if page > 1:
            url += f"?page={page}"
        try:
            with self.listing_slots, self._open(url) as resp:
                html = resp.read().decode("utf-8", errors="replace")
        except (http.client.HTTPException, OSError) as e:
            raise BoxError(f"Network error while listing folder: {e!r}") from e
        idx = html.find(_STREAM_MARKER)
        if idx < 0:
            if "password" in html.lower() and "shared" in html.lower():
                raise BoxError("This shared link is password protected (not supported yet).", retryable=False)
            raise BoxError("Box returned a page without folder data (possibly rate limited).")
        try:
            data, _ = json.JSONDecoder().raw_decode(html, idx + len(_STREAM_MARKER))
        except json.JSONDecodeError as e:
            raise BoxError(f"Could not read folder data from Box: {e}") from e
        folder = data.get(_FOLDER_KEY)
        if not folder:
            raise BoxError("Box page did not contain a folder listing.", retryable=False)
        items = []
        for raw in folder.get("items", []):
            kind = raw.get("type")
            if kind not in ("folder", "file"):
                continue  # web links, etc.
            perms = raw.get("grantedPermissions") or {}
            items.append(
                Item(
                    type=kind,
                    id=int(raw["id"]),
                    name=str(raw.get("name") or raw["id"]),
                    size=int(raw.get("itemSize") or 0),
                    modified=int(raw.get("contentUpdated") or raw.get("date") or 0),
                    can_download=bool(perms.get("itemDownload", True)),
                )
            )
        return FolderPage(
            folder_id=int(folder.get("currentFolderID") or folder_id or 0),
            folder_name=str(folder.get("currentFolderName") or ""),
            page=int(folder.get("pageNumber") or page),
            page_count=int(folder.get("pageCount") or 1),
            allow_download=bool(folder.get("allowFolderDownload", True)),
            items=items,
        )

    def list_folder(self, folder_id: int | None, retries: int = 6) -> tuple[FolderPage, list[Item]]:
        """All items of a folder (every page). Retries each page on transient errors."""
        first = self._with_retries(lambda: self.list_folder_page(folder_id, 1), retries)
        items = list(first.items)
        pages = list(range(2, first.page_count + 1))
        if pages:
            with cf.ThreadPoolExecutor(max_workers=min(6, len(pages))) as pool:
                results = pool.map(
                    lambda p: self._with_retries(lambda: self.list_folder_page(first.folder_id, p), retries), pages
                )
                for result in results:
                    items.extend(result.items)
        return first, items

    @staticmethod
    def _with_retries(fn, retries: int):
        delay = 2.0
        for attempt in range(retries + 1):
            try:
                return fn()
            except BoxError as e:
                if not e.retryable or attempt == retries:
                    raise
                time.sleep(e.retry_after if e.retry_after is not None else delay)
                delay = min(delay * 2, 120)

    # ----------------------------------------------------------------- download
    def download_url(self, file_id: int) -> str:
        q = urllib.parse.urlencode(
            {"rm": "box_download_shared_file", "shared_name": self.link.shared_name, "file_id": f"f_{file_id}"}
        )
        return f"https://{self.link.host}/index.php?{q}"

    def open_download(self, file_id: int, offset: int = 0):
        """Open a streaming response for a file, starting at byte `offset`.

        Returns (response, status). status 206 means the server honoured the offset;
        200 means it is sending the whole file from the start.
        """
        headers = {"Range": f"bytes={offset}-"} if offset > 0 else {}
        resp = self._open(self.download_url(file_id), headers)
        return resp, resp.status
