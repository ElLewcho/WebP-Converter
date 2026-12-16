"""Small desktop GUI: webpconv-gui

Tkinter isn't thread-safe, so the conversion runs on a worker thread that only
puts results on a queue; the GUI thread polls that queue with after() and does
all the widget updates itself.
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .core import SUPPORTED_EXTENSIONS, Options, Result, Status, convert_many, find_images, format_bytes, plan_jobs, summarise

_FILETYPES = [("Images", " ".join(f"*{e}" for e in sorted(SUPPORTED_EXTENSIONS))), ("All files", "*.*")]


class App(ttk.Frame):
    def __init__(self, root: tk.Tk) -> None:
        super().__init__(root, padding=12)
        self.root = root
        self.inputs: list[str] = []
        self.events: queue.Queue = queue.Queue()
        self.running = False

        root.title(f"WebP Converter {__version__}")
        root.minsize(560, 520)
        self.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self.quality = tk.IntVar(value=80)
        self.lossless = tk.BooleanVar(value=False)
        self.recursive = tk.BooleanVar(value=True)
        self.max_width = tk.IntVar(value=0)
        self.keep_metadata = tk.BooleanVar(value=True)
        self.overwrite = tk.BooleanVar(value=False)
        self.skip_larger = tk.BooleanVar(value=False)
        self.out_mode = tk.StringVar(value="beside")
        self.out_dir = tk.StringVar(value="")

        self._build()

    # --- Layout -------------------------------------------------------------------
    def _build(self) -> None:
        src = ttk.LabelFrame(self, text="Images", padding=8)
        src.grid(row=0, column=0, sticky="nsew")
        src.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.input_list = tk.Listbox(src, height=6, activestyle="none")
        self.input_list.grid(row=0, column=0, columnspan=4, sticky="nsew")
        src.rowconfigure(0, weight=1)
        buttons = ttk.Frame(src)
        buttons.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        ttk.Button(buttons, text="Add files...", command=self._add_files).pack(side="left")
        ttk.Button(buttons, text="Add folder...", command=self._add_folder).pack(side="left", padx=4)
        ttk.Button(buttons, text="Clear", command=self._clear).pack(side="left")
        ttk.Checkbutton(buttons, text="Include sub-folders", variable=self.recursive).pack(side="right")

        out = ttk.LabelFrame(self, text="Save to", padding=8)
        out.grid(row=1, column=0, sticky="ew", pady=8)
        out.columnconfigure(1, weight=1)
        ttk.Radiobutton(out, text="Next to the originals", value="beside", variable=self.out_mode).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(out, text="Folder:", value="folder", variable=self.out_mode).grid(row=1, column=0, sticky="w")
        ttk.Entry(out, textvariable=self.out_dir).grid(row=1, column=1, sticky="ew", padx=4)
        ttk.Button(out, text="Browse...", command=self._pick_out).grid(row=1, column=2)

        opts = ttk.LabelFrame(self, text="Options", padding=8)
        opts.grid(row=2, column=0, sticky="ew")
        opts.columnconfigure(1, weight=1)
        ttk.Label(opts, text="Quality").grid(row=0, column=0, sticky="w")
        self.quality_scale = ttk.Scale(opts, from_=0, to=100, variable=self.quality, command=lambda v: self.quality.set(round(float(v))))
        self.quality_scale.grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Label(opts, textvariable=self.quality, width=3).grid(row=0, column=2)
        ttk.Checkbutton(opts, text="Lossless", variable=self.lossless, command=self._toggle_quality).grid(row=0, column=3, padx=(8, 0))
        ttk.Label(opts, text="Max width (0 = keep)").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Spinbox(opts, from_=0, to=20000, increment=100, textvariable=self.max_width, width=8).grid(row=1, column=1, sticky="w", padx=4, pady=(6, 0))
        checks = ttk.Frame(opts)
        checks.grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Checkbutton(checks, text="Keep EXIF and colour profile", variable=self.keep_metadata).pack(side="left")
        ttk.Checkbutton(checks, text="Overwrite existing", variable=self.overwrite).pack(side="left", padx=12)
        ttk.Checkbutton(checks, text="Skip if larger", variable=self.skip_larger).pack(side="left")

        run = ttk.Frame(self)
        run.grid(row=3, column=0, sticky="ew", pady=8)
        run.columnconfigure(1, weight=1)
        self.convert_button = ttk.Button(run, text="Convert", command=self._start)
        self.convert_button.grid(row=0, column=0)
        self.progress = ttk.Progressbar(run, mode="determinate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=8)
        self.status = ttk.Label(self, text="Add some images to start.")
        self.status.grid(row=4, column=0, sticky="w")

        self.log = tk.Text(self, height=8, state="disabled", wrap="none")
        self.log.grid(row=5, column=0, sticky="nsew", pady=(6, 0))
        self.rowconfigure(5, weight=1)

    # --- Actions ------------------------------------------------------------------
    def _add_files(self) -> None:
        for f in filedialog.askopenfilenames(title="Choose images", filetypes=_FILETYPES):
            self._add_input(f)

    def _add_folder(self) -> None:
        folder = filedialog.askdirectory(title="Choose a folder of images")
        if folder:
            self._add_input(folder)

    def _add_input(self, path: str) -> None:
        if path not in self.inputs:
            self.inputs.append(path)
            self.input_list.insert("end", path)

    def _clear(self) -> None:
        self.inputs.clear()
        self.input_list.delete(0, "end")

    def _pick_out(self) -> None:
        folder = filedialog.askdirectory(title="Choose where to save the WebP files")
        if folder:
            self.out_dir.set(folder)
            self.out_mode.set("folder")

    def _toggle_quality(self) -> None:
        self.quality_scale.state(["disabled"] if self.lossless.get() else ["!disabled"])

    def _write_log(self, line: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _start(self) -> None:
        if self.running:
            return
        if not self.inputs:
            messagebox.showinfo("Nothing to convert", "Add some images or a folder first.")
            return
        out_dir = None
        if self.out_mode.get() == "folder":
            out_dir = self.out_dir.get().strip()
            if not out_dir:
                messagebox.showerror("No output folder", "Choose an output folder, or pick 'Next to the originals'.")
                return
        try:
            max_width = int(self.max_width.get())
            options = Options(
                quality=int(self.quality.get()),
                lossless=self.lossless.get(),
                max_width=max_width or None,
                keep_metadata=self.keep_metadata.get(),
                overwrite=self.overwrite.get(),
                skip_larger=self.skip_larger.get(),
            )
            jobs = plan_jobs(find_images(self.inputs, recursive=self.recursive.get()), out_dir)
        except (ValueError, tk.TclError, FileNotFoundError) as exc:
            messagebox.showerror("Can't start", str(exc))
            return
        if not jobs:
            messagebox.showinfo("No images found", "No JPEG, PNG, GIF, BMP or TIFF files in what you added.")
            return

        self.running = True
        self.convert_button.state(["disabled"])
        self.progress.configure(maximum=len(jobs), value=0)
        self.status.configure(text=f"Converting {len(jobs)} image(s)...")
        self._write_log(f"--- {len(jobs)} image(s) ---")
        threading.Thread(target=self._work, args=(jobs, options), daemon=True).start()
        self.after(100, self._poll)

    def _work(self, jobs, options) -> None:
        # Worker thread: no widget calls here, only queue puts.
        try:
            results = convert_many(jobs, options, on_result=lambda r: self.events.put(("result", r)))
            self.events.put(("done", results))
        except Exception as exc:  # noqa: BLE001 - shown to the user instead of dying silently
            self.events.put(("crash", exc))

    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "result":
                    self._on_result(payload)
                elif kind == "done":
                    self._on_done(payload)
                    return
                else:
                    self._finish(f"Stopped by an error: {payload}")
                    messagebox.showerror("Conversion stopped", str(payload))
                    return
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _on_result(self, r: Result) -> None:
        # Not progress.step(): it wraps back to 0 at the maximum, so a finished run showed an empty bar.
        self.progress.configure(value=float(self.progress.cget("value")) + 1)
        name = Path(r.job.source).name
        if r.status is Status.CONVERTED:
            self._write_log(f"{name}: {format_bytes(r.in_bytes)} -> {format_bytes(r.out_bytes)}")
        elif r.status is Status.FAILED:
            self._write_log(f"{name}: FAILED - {r.error}")
        else:
            self._write_log(f"{name}: {r.status.value}")

    def _on_done(self, results: list[Result]) -> None:
        s = summarise(results)
        text = f"{s.converted} converted, {s.skipped} skipped, {s.failed} failed."
        if s.converted:
            text += f" Saved {format_bytes(s.saved_bytes)} ({s.saved_percent:.0f}%)."
        self._finish(text)

    def _finish(self, text: str) -> None:
        self.running = False
        self.convert_button.state(["!disabled"])
        self.status.configure(text=text)
        self._write_log(text)


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
