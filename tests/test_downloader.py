"""Offline tests: run with `python -m unittest discover tests`."""

from __future__ import annotations

import http.server
import os
import tempfile
import threading
import unittest

from lionbox_downloader.box import Item, parse_shared_link
from lionbox_downloader.engine import Engine
from lionbox_downloader.paths import safe_name, unique_name
from lionbox_downloader.state import path_included

LINK = "https://lion.app.box.com/s/abc123/folder/42"


class PathTests(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(safe_name('a<b>c:d"e/f\\g|h?i*j'), "a_b_c_d_e_f_g_h_i_j")
        self.assertEqual(safe_name("report. "), "report")
        self.assertEqual(safe_name("CON.txt"), "_CON.txt")
        self.assertEqual(safe_name(""), "_")
        long = "x" * 400 + ".jpeg"
        self.assertTrue(safe_name(long).endswith(".jpeg"))
        self.assertLessEqual(len(safe_name(long).encode()), 200)

    def test_unique_name_case_insensitive(self):
        taken: set[str] = set()
        self.assertEqual(unique_name("Photo.JPG", 1, taken), "Photo.JPG")
        self.assertEqual(unique_name("photo.jpg", 2, taken), "photo (2).jpg")

    def test_include(self):
        self.assertTrue(path_included("Root/REMCL/a/b.jpg", ["REMCL"]))
        self.assertTrue(path_included("Root/Reports/Monthly report/x.pdf", ["reports/monthly report"]))
        self.assertFalse(path_included("Root/REMCLX/a.jpg", ["REMCL"]))
        self.assertTrue(path_included("Root/loose.docx", ["."]))
        self.assertFalse(path_included("Root/REMCL/a.jpg", ["."]))

    def test_parse_link(self):
        link = parse_shared_link("https://lion.app.box.com/s/a8vnnr0bgi34/folder/237112012605/")
        self.assertEqual((link.host, link.shared_name, link.folder_id), ("lion.app.box.com", "a8vnnr0bgi34", 237112012605))
        self.assertIsNone(parse_shared_link("lion.app.box.com/s/abc").folder_id)
        with self.assertRaises(ValueError):
            parse_shared_link("https://example.com/s/abc")


# ---------------------------------------------------------------- fake server
FILES = {
    1: os.urandom(3 * 1024 * 1024 + 17),
    2: os.urandom(1500),
    3: b"",
}


class FakeBox(http.server.BaseHTTPRequestHandler):
    drops: dict[int, int] = {}  # file id -> how many times to cut the connection mid-way
    rate_limit_once = set()  # file ids that get one 429 first
    html_once = set()  # file ids that get one HTML error page first
    ignore_range = False

    def log_message(self, *a):
        pass

    def do_GET(self):
        fid = int(self.path.rsplit("/", 1)[-1])
        if fid in self.rate_limit_once:
            self.rate_limit_once.discard(fid)
            self.send_response(429)
            self.send_header("Retry-After", "0")
            self.end_headers()
            return
        if fid in self.html_once:
            self.html_once.discard(fid)
            body = b"<html>Please try again later</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        data = FILES[fid]
        start = 0
        rng = self.headers.get("Range")
        if rng and not self.ignore_range:
            start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            self.send_response(200)
        body = data[start:]
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.drops.get(fid, 0) > 0 and len(body) > 2:
            self.drops[fid] -= 1
            self.wfile.write(body[: len(body) // 2])
            self.wfile.flush()
            self.connection.close()
            return
        self.wfile.write(body)


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeBox)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def make_engine(self, dest):
        eng = Engine(LINK, dest, workers=3, retries=4, log=lambda m: None)
        eng.client.download_url = lambda fid: f"http://127.0.0.1:{self.port}/f/{fid}"
        listing = {
            42: ("Root", [Item("folder", 7, "Sub:Folder", 0, 0, True), Item("file", 1, "big.bin", len(FILES[1]), 1700000000, True)]),
            7: ("Sub:Folder", [Item("file", 2, "small.txt", len(FILES[2]), 0, True), Item("file", 3, "empty.txt", 0, 0, True)]),
        }

        class Page:
            def __init__(self, fid):
                self.folder_id, self.folder_name, self.allow_download = fid, listing[fid][0], True

        eng.client.list_folder = lambda fid: (Page(fid), listing[fid][1])
        eng._sleep = lambda s: None  # no real waiting in tests
        return eng

    def check_files(self, dest):
        def read(*parts):
            with open(os.path.join(dest, *parts), "rb") as fh:
                return fh.read()

        self.assertEqual(read("Root", "big.bin"), FILES[1])
        self.assertEqual(read("Root", "Sub_Folder", "small.txt"), FILES[2])
        self.assertEqual(os.path.getsize(os.path.join(dest, "Root", "Sub_Folder", "empty.txt")), 0)
        self.assertEqual(int(os.path.getmtime(os.path.join(dest, "Root", "big.bin"))), 1700000000)

    def test_download_with_drops_and_rate_limit(self):
        FakeBox.drops = {1: 2, 2: 1}
        FakeBox.rate_limit_once = {1}
        with tempfile.TemporaryDirectory() as dest:
            eng = self.make_engine(dest)
            self.assertTrue(eng.run())
            self.check_files(dest)
            self.assertEqual(eng.progress.done_bytes, eng.progress.total_bytes)
            eng.close()
            # Second run: nothing left to do.
            eng = self.make_engine(dest)
            self.assertTrue(eng.run())
            eng.close()

    def test_html_error_page_is_not_saved(self):
        FakeBox.drops, FakeBox.rate_limit_once, FakeBox.html_once = {}, set(), {1, 2}
        with tempfile.TemporaryDirectory() as dest:
            eng = self.make_engine(dest)
            eng.scan()
            os.makedirs(os.path.join(dest, "Root"), exist_ok=True)
            with open(os.path.join(dest, "Root", "big.bin.part"), "wb") as fh:
                fh.write(FILES[1][:500000])
            self.assertTrue(eng.download())
            self.check_files(dest)
            eng.close()

    def test_resume_from_partial_file(self):
        FakeBox.drops, FakeBox.rate_limit_once = {}, set()
        with tempfile.TemporaryDirectory() as dest:
            eng = self.make_engine(dest)
            eng.scan()
            os.makedirs(os.path.join(dest, "Root"), exist_ok=True)
            with open(os.path.join(dest, "Root", "big.bin.part"), "wb") as fh:
                fh.write(FILES[1][:1000000])
            self.assertTrue(eng.download())
            self.check_files(dest)
            eng.close()

    def test_server_ignores_range(self):
        FakeBox.drops, FakeBox.rate_limit_once = {1: 1}, set()
        FakeBox.ignore_range = True
        try:
            with tempfile.TemporaryDirectory() as dest:
                eng = self.make_engine(dest)
                self.assertTrue(eng.run())
                self.check_files(dest)
                eng.close()
        finally:
            FakeBox.ignore_range = False


if __name__ == "__main__":
    unittest.main()
