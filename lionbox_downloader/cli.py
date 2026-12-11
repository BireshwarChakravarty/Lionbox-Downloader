"""Command-line interface.

    lionbox-downloader "https://lion.app.box.com/s/XXXX/folder/1234" --dest ~/Downloads/Lionbox
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
import time

from .engine import Engine, human_size, human_time
from .system import keep_awake


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="lionbox-downloader",
        description="Download an entire Box / Lionbox shared folder, with resume and automatic retries.",
    )
    ap.add_argument("url", help="the shared link, e.g. https://lion.app.box.com/s/<code>/folder/<id>")
    ap.add_argument("-d", "--dest", default=".", help="folder to save into (default: current folder)")
    ap.add_argument("-w", "--workers", type=int, default=4, help="parallel downloads, 1-16 (default 4)")
    ap.add_argument(
        "-i",
        "--include",
        action="append",
        default=[],
        metavar="PATH",
        help="only download this sub-folder (path inside the share, e.g. 'REMCL' or 'Reports/Monthly report'). "
        "Repeat for several.",
    )
    ap.add_argument("--rescan", action="store_true", help="re-list Box to pick up new or changed files")
    ap.add_argument("--list", action="store_true", help="scan only and print the top-level folders with sizes")
    ap.add_argument("--retries", type=int, default=8, help="attempts per file before giving up for this run")
    ap.add_argument(
        "--forever",
        action="store_true",
        help="keep going until everything is downloaded, retrying failed files every 10 minutes",
    )
    return ap


def _status_line(e: Engine) -> str:
    p = e.progress
    if p.phase == "scanning":
        return f"Scanning: {p.folders_scanned:,}/{p.folders_queued:,} folders, {p.files_found:,} files, {human_size(p.bytes_found)}"
    if p.phase == "downloading":
        left = max(p.total_bytes - p.done_bytes, 0)
        eta = left / p.speed if p.speed > 0 else float("inf")
        pct = 100 * p.done_bytes / p.total_bytes if p.total_bytes else 100
        return (
            f"{pct:5.1f}%  {human_size(p.done_bytes)} / {human_size(p.total_bytes)}  "
            f"files {p.done_files:,}/{p.total_files:,}  failed {p.failed_files}  "
            f"{human_size(p.speed)}/s  ETA {human_time(eta)}"
        )
    return ""


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    interactive = sys.stdout.isatty()
    width = 0

    def log(msg: str) -> None:
        nonlocal width
        if interactive and width:
            sys.stdout.write("\r" + " " * width + "\r")
            width = 0
        print(msg, flush=True)

    engine = Engine(args.url, args.dest, workers=args.workers, include=args.include, retries=args.retries, log=log)

    def on_signal(*_):
        log("\nStopping after the current chunk... (press Ctrl+C again to force quit)")
        engine.stop()
        signal.signal(signal.SIGINT, signal.SIG_DFL)

    signal.signal(signal.SIGINT, on_signal)

    done_flag = threading.Event()

    def ticker():
        nonlocal width
        last_print = 0.0
        while not done_flag.wait(1):
            line = _status_line(engine)
            if not line:
                continue
            if interactive:
                line = line[:150]
                sys.stdout.write("\r" + line.ljust(width))
                sys.stdout.flush()
                width = len(line)
            elif time.time() - last_print > 60:
                print(line, flush=True)
                last_print = time.time()

    t = threading.Thread(target=ticker, daemon=True)
    t.start()
    ok = False
    try:
        if args.list:
            try:
                engine.scan(rescan=args.rescan)
            except Exception as e:  # Stopped or BoxError
                done_flag.set()
                log(f"Scan did not finish: {str(e) or 'paused'}. Run the same command again to continue.")
                return 1
            done_flag.set()
            log("")
            for name, count, size in engine.state.top_level_folders():
                log(f"{human_size(size):>10}  {count:>7,} files  {name or '(files directly in the shared folder)'}")
            return 0
        rescan = args.rescan
        with keep_awake():
            while True:
                ok = engine.run(rescan=rescan)
                rescan = False
                if ok or not args.forever or engine.stop_event.is_set() or engine.progress.phase == "error":
                    break
                log("Some files failed; retrying in 10 minutes (Ctrl+C to stop)...")
                if engine.stop_event.wait(600):
                    break
    finally:
        done_flag.set()
        report = engine.write_failed_report()
        if report:
            log(f"List of files that could not be downloaded: {report}")
        engine.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
