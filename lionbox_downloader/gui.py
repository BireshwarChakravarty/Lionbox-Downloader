"""Desktop window (Tkinter, ships with Python on Windows and macOS)."""

from __future__ import annotations

import json
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .engine import Engine, human_size, human_time
from .system import keep_awake, open_folder

SETTINGS = os.path.join(os.path.expanduser("~"), ".lionbox-downloader.json")
LOOSE = "."  # key for files sitting directly in the shared folder
CHECK, UNCHECK = "☑", "☐"


def load_settings() -> dict:
    try:
        with open(SETTINGS, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def save_settings(data: dict) -> None:
    try:
        with open(SETTINGS, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
    except Exception:
        pass


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.engine: Engine | None = None
        self.thread: threading.Thread | None = None
        self.logq: queue.Queue[str] = queue.Queue()
        self.checked: dict[str, bool] = {}
        s = load_settings()

        root.title("Lionbox Downloader")
        root.geometry("900x700")
        root.minsize(760, 560)
        pad = {"padx": 8, "pady": 4}

        top = ttk.Frame(root)
        top.pack(fill="x", **pad)
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Shared link:").grid(row=0, column=0, sticky="w")
        self.url = tk.StringVar(value=s.get("url", ""))
        ttk.Entry(top, textvariable=self.url).grid(row=0, column=1, columnspan=2, sticky="ew", pady=2)
        ttk.Label(top, text="Save to:").grid(row=1, column=0, sticky="w")
        self.dest = tk.StringVar(value=s.get("dest", os.path.join(os.path.expanduser("~"), "Downloads", "Lionbox")))
        ttk.Entry(top, textvariable=self.dest).grid(row=1, column=1, sticky="ew", pady=2)
        ttk.Button(top, text="Browse...", command=self.browse).grid(row=1, column=2, padx=(6, 0))

        opts = ttk.Frame(root)
        opts.pack(fill="x", **pad)
        ttk.Label(opts, text="Parallel downloads:").pack(side="left")
        self.workers = tk.IntVar(value=int(s.get("workers", 4)))
        ttk.Spinbox(opts, from_=1, to=16, width=4, textvariable=self.workers).pack(side="left", padx=(4, 16))
        self.rescan = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Re-check Box for new/changed files", variable=self.rescan).pack(side="left")

        btns = ttk.Frame(root)
        btns.pack(fill="x", **pad)
        self.scan_btn = ttk.Button(btns, text="1. Scan folders", command=self.do_scan)
        self.scan_btn.pack(side="left")
        self.start_btn = ttk.Button(btns, text="2. Start download", command=self.do_start)
        self.start_btn.pack(side="left", padx=6)
        self.pause_btn = ttk.Button(btns, text="Pause", command=self.do_pause, state="disabled")
        self.pause_btn.pack(side="left")
        ttk.Button(btns, text="Open folder", command=lambda: open_folder(self.dest.get())).pack(side="right")

        panes = ttk.PanedWindow(root, orient="vertical")
        panes.pack(fill="both", expand=True, **pad)

        fbox = ttk.LabelFrame(panes, text="Folders to download (click to tick / untick)")
        self.tree = ttk.Treeview(fbox, columns=("files", "size"), height=7)
        self.tree.heading("#0", text="Folder")
        self.tree.heading("files", text="Files")
        self.tree.heading("size", text="Size")
        self.tree.column("#0", width=500)
        self.tree.column("files", width=90, anchor="e")
        self.tree.column("size", width=110, anchor="e")
        self.tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(fbox, orient="vertical", command=self.tree.yview)
        sb.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Button-1>", self.toggle)
        self.tree.insert("", "end", iid="__hint__", text="Press '1. Scan folders' to see what is in the link "
                         "(or just press '2. Start download' to get everything).")
        panes.add(fbox, weight=2)

        prog = ttk.LabelFrame(panes, text="Progress")
        self.bar = ttk.Progressbar(prog, maximum=1000)
        self.bar.pack(fill="x", padx=6, pady=(6, 2))
        self.status = tk.StringVar(value="Ready.")
        ttk.Label(prog, textvariable=self.status).pack(anchor="w", padx=6)
        self.active = tk.Listbox(prog, height=5)
        self.active.pack(fill="both", expand=True, padx=6, pady=4)
        panes.add(prog, weight=1)

        lbox = ttk.LabelFrame(panes, text="Log")
        self.logtext = tk.Text(lbox, height=8, wrap="word", state="disabled")
        lsb = ttk.Scrollbar(lbox, orient="vertical", command=self.logtext.yview)
        self.logtext.configure(yscrollcommand=lsb.set)
        self.logtext.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")
        panes.add(lbox, weight=1)

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(300, self.tick)

    # ------------------------------------------------------------------ UI
    def browse(self):
        d = filedialog.askdirectory(initialdir=self.dest.get() or os.path.expanduser("~"))
        if d:
            self.dest.set(d)

    def log(self, msg: str):
        self.logq.put(msg)

    def toggle(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid or iid == "__hint__" or self.busy():
            return
        self.checked[iid] = not self.checked.get(iid, True)
        self._render_row(iid)

    def _render_row(self, iid: str):
        name = "(files directly in the shared folder)" if iid == LOOSE else iid
        self.tree.item(iid, text=f"{CHECK if self.checked.get(iid, True) else UNCHECK}  {name}")

    def fill_folders(self):
        if not self.engine:
            return
        rows = self.engine.state.top_level_folders()
        self.tree.delete(*self.tree.get_children())
        for name, count, size in rows:
            iid = name or LOOSE
            self.checked.setdefault(iid, True)
            self.tree.insert("", "end", iid=iid, values=(f"{count:,}", human_size(size)))
            self._render_row(iid)

    def selected_include(self) -> list[str]:
        keys = [k for k in self.tree.get_children() if k != "__hint__"]
        if not keys or all(self.checked.get(k, True) for k in keys):
            return []  # everything
        return [k for k in keys if self.checked.get(k, True)]

    def busy(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def set_running(self, running: bool):
        self.scan_btn.configure(state="disabled" if running else "normal")
        self.start_btn.configure(state="disabled" if running else "normal")
        self.pause_btn.configure(state="normal" if running else "disabled")

    # ------------------------------------------------------------- actions
    def _make_engine(self, include: list[str]) -> Engine | None:
        url, dest = self.url.get().strip(), self.dest.get().strip()
        if not url or not dest:
            messagebox.showwarning("Lionbox Downloader", "Please paste the shared link and choose where to save.")
            return None
        try:
            workers = int(self.workers.get())
        except (tk.TclError, ValueError):
            workers = 4
        save_settings({"url": url, "dest": dest, "workers": workers})
        if self.engine:
            self.engine.close()
            self.engine = None
        try:
            self.engine = Engine(url, dest, workers=workers, include=include, log=self.log)
        except Exception as e:
            messagebox.showerror("Lionbox Downloader", str(e))
            return None
        return self.engine

    def _run(self, job):
        def target():
            try:
                with keep_awake():
                    job()
            except Exception as e:  # never let the thread die silently
                self.log(f"Unexpected error: {e!r}")

        self.set_running(True)
        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()

    def do_scan(self):
        eng = self._make_engine([])
        if not eng:
            return
        rescan = self.rescan.get()

        def job():
            try:
                eng.scan(rescan=rescan)
                eng.progress.phase = "scanned"
            except Exception as e:
                eng.progress.phase = "stopped"
                self.log(f"Scan stopped: {str(e) or 'paused'}. Press Scan again to continue where it left off.")

        self._run(job)

    def do_start(self):
        eng = self._make_engine(self.selected_include())
        if not eng:
            return
        rescan = self.rescan.get()
        self.rescan.set(False)
        self._run(lambda: (eng.run(rescan=rescan), eng.write_failed_report()))

    def do_pause(self):
        if self.engine:
            self.engine.stop()
            self.status.set("Pausing... finishing the current chunk")

    def on_close(self):
        if self.busy():
            if not messagebox.askyesno(
                "Lionbox Downloader", "A download is running. Pause it and quit? Progress is saved."
            ):
                return
            if self.engine:
                self.engine.stop()
            self.thread.join(timeout=10)
        if self.engine:
            self.engine.close()
        self.root.destroy()

    # ---------------------------------------------------------------- poll
    def tick(self):
        lines = []
        while True:
            try:
                lines.append(self.logq.get_nowait())
            except queue.Empty:
                break
        if lines:
            self.logtext.configure(state="normal")
            self.logtext.insert("end", "\n".join(lines) + "\n")
            self.logtext.see("end")
            self.logtext.configure(state="disabled")

        eng = self.engine
        if eng:
            p = eng.progress
            if p.phase == "scanning":
                self.status.set(
                    f"Scanning: {p.folders_scanned:,} of {p.folders_queued:,} folders listed, "
                    f"{p.files_found:,} files ({human_size(p.bytes_found)}) found so far"
                )
                self.bar.configure(mode="indeterminate")
                self.bar.step(10)
            elif p.phase in ("downloading", "finished", "stopped") and p.total_bytes:
                self.bar.configure(mode="determinate")
                self.bar["value"] = 1000 * p.done_bytes / p.total_bytes
                left = max(p.total_bytes - p.done_bytes, 0)
                eta = left / p.speed if p.speed > 0 and p.phase == "downloading" else float("inf")
                self.status.set(
                    f"{100 * p.done_bytes / p.total_bytes:.1f}%   {human_size(p.done_bytes)} of "
                    f"{human_size(p.total_bytes)}   files {p.done_files:,} / {p.total_files:,}   "
                    f"failed {p.failed_files}   {human_size(p.speed)}/s   time left {human_time(eta)}"
                )
            elif p.phase == "error":
                self.status.set(f"Error: {p.message}")
            with eng.lock:
                active = [
                    f"{name}  —  {human_size(done)} / {human_size(size)}" for name, done, size in p.active.values()
                ]
            if list(self.active.get(0, "end")) != active:
                self.active.delete(0, "end")
                for a in active:
                    self.active.insert("end", a)

        if self.thread is not None and not self.thread.is_alive():
            self.thread = None
            self.set_running(False)
            self.bar.configure(mode="determinate")
            if eng and eng.progress.phase in ("scanned", "finished", "stopped"):
                if eng.progress.phase == "scanned":
                    self.bar["value"] = 0
                    self.status.set(
                        f"Found {eng.progress.files_found:,} files ({human_size(eng.progress.bytes_found)}). "
                        "Untick anything you don't need, then press Start."
                    )
                self.fill_folders()
        self.root.after(500, self.tick)


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if os.name == "nt" else ttk.Style().theme_use())
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
