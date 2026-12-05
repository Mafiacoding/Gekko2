"""Native Windows desktop interface for the fail-closed Gekko2 converter."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .pipeline import ConversionOptions, ConverterPipeline, PipelineEvent
from .tools import Toolchain


class ConverterGui(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Gekko2 Wii U Converter")
        self.geometry("1040x780")
        self.minsize(860, 640)
        self.configure(bg="#10151d")
        self.events: queue.Queue = queue.Queue()
        self.pipeline: ConverterPipeline | None = None
        self.worker: threading.Thread | None = None
        self.last_report: dict = {}
        self.settings_path = self._settings_path()
        self.vars = {
            key: tk.StringVar()
            for key in (
                "input", "output", "config", "bios", "root", "analyzer",
                "recompiler", "chdman", "devkitpro", "bash", "manifest",
            )
        }
        self.keep_work = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="Select a PS2 ISO/CHD to inspect or convert.")
        self.stage = tk.StringVar(value="Idle")
        self._configure_style()
        self._build()
        self._auto_detect(initial=True)
        self._load_settings()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(100, self._poll)

    @staticmethod
    def _settings_path() -> Path:
        if os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
            return base / "Gekko2" / "converter-settings.json"
        return Path.home() / ".config" / "gekko2" / "converter-settings.json"

    def _configure_style(self):
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("TFrame", background="#10151d")
        style.configure("Card.TFrame", background="#18212d")
        style.configure("TLabel", background="#10151d", foreground="#dce6f2", font=("Segoe UI", 10))
        style.configure("Card.TLabel", background="#18212d", foreground="#dce6f2", font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 22), foreground="#ffffff")
        style.configure("Subtitle.TLabel", foreground="#93a7bc", font=("Segoe UI", 10))
        style.configure("Stage.TLabel", background="#18212d", foreground="#77d5b2", font=("Segoe UI Semibold", 11))
        style.configure("TButton", padding=(12, 7), font=("Segoe UI", 10))
        style.configure("Accent.TButton", background="#167d68", foreground="#ffffff")
        style.map("Accent.TButton", background=[("active", "#1b9a80"), ("disabled", "#34454a")])
        style.configure("TEntry", fieldbackground="#ffffff", foreground="#10151d")
        style.configure("TCheckbutton", background="#18212d", foreground="#dce6f2")
        style.configure("TNotebook", background="#10151d", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(16, 9), font=("Segoe UI", 10))

    def _build(self):
        header = ttk.Frame(self, padding=(24, 20, 24, 8))
        header.pack(fill="x")
        ttk.Label(header, text="Gekko2 Wii U Converter", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="ISO/CHD → pinned PS2Recomp → verified AOT → RPX/WUHB package  •  fail-closed, local only",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(5, 0))

        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True, padx=24, pady=12)
        convert = ttk.Frame(notebook, padding=16)
        tools = ttk.Frame(notebook, padding=16)
        logs = ttk.Frame(notebook, padding=12)
        notebook.add(convert, text="Convert")
        notebook.add(tools, text="Toolchain")
        notebook.add(logs, text="Logs and coverage")
        self._build_convert(convert)
        self._build_tools(tools)
        self._build_logs(logs)

        footer = ttk.Frame(self, padding=(24, 0, 24, 16))
        footer.pack(fill="x")
        ttk.Label(
            footer,
            text=f"v{__version__}  •  Output is cross-built but not Cemu/Wii U verified. Hardware emulation remains required.",
            style="Subtitle.TLabel",
        ).pack(side="left")

    def _path_row(self, parent, row: int, label: str, key: str, kind: str, required: str = ""):
        ttk.Label(parent, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(parent, textvariable=self.vars[key], width=80).grid(row=row, column=1, sticky="ew", pady=6)
        command = lambda: self._browse(key, kind)
        ttk.Button(parent, text="Browse…", command=command).grid(row=row, column=2, padx=(10, 0), pady=6)
        if required:
            ttk.Label(parent, text=required, style="Card.TLabel").grid(row=row, column=3, sticky="w", padx=(8, 0))

    def _build_convert(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=18)
        card.pack(fill="x")
        card.columnconfigure(1, weight=1)
        self._path_row(card, 0, "PS2 disc (.iso/.chd)", "input", "image")
        self._path_row(card, 1, "Output folder", "output", "directory")
        self._path_row(card, 2, "Ghidra TOML (stripped retail ELF)", "config", "toml", "recommended")
        self._path_row(card, 3, "Your 4 MiB PS2 BIOS (optional)", "bios", "bios")
        ttk.Checkbutton(
            card,
            text="Keep private intermediate files for diagnosis (generated game code stays on this PC)",
            variable=self.keep_work,
        ).grid(row=4, column=1, columnspan=2, sticky="w", pady=(8, 2))

        warning = tk.Text(card, height=5, wrap="word", borderwidth=0, bg="#222b36", fg="#b8c8d8", font=("Segoe UI", 9))
        warning.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(14, 0))
        warning.insert(
            "1.0",
            "Full-coverage mode is intentionally strict. Every generated function must pass the pinned parser and ELF binding; "
            "unbridged runtime stubs or unsupported instructions block export. A successful build is not proof of gameplay or speed. "
            "IOP, VU, GS, DMA and other PS2 hardware still run through Gekko2.",
        )
        warning.configure(state="disabled")

        action = ttk.Frame(parent, style="Card.TFrame", padding=18)
        action.pack(fill="x", pady=(14, 0))
        self.inspect_button = ttk.Button(action, text="Inspect disc", command=lambda: self._start(True))
        self.inspect_button.pack(side="left")
        self.convert_button = ttk.Button(action, text="Convert and build", style="Accent.TButton", command=lambda: self._start(False))
        self.convert_button.pack(side="left", padx=10)
        self.cancel_button = ttk.Button(action, text="Cancel", command=self._cancel, state="disabled")
        self.cancel_button.pack(side="left")
        self.open_button = ttk.Button(action, text="Open output", command=self._open_output, state="disabled")
        self.open_button.pack(side="right")
        ttk.Label(action, textvariable=self.stage, style="Stage.TLabel").pack(side="right", padx=18)
        self.progress = ttk.Progressbar(action, mode="determinate", maximum=100)
        self.progress.pack(fill="x", side="bottom", pady=(16, 0))
        ttk.Label(parent, textvariable=self.status, wraplength=900).pack(fill="x", pady=(14, 0))

    def _build_tools(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=18)
        card.pack(fill="both", expand=True)
        card.columnconfigure(1, weight=1)
        rows = (
            ("Gekko2 source folder", "root", "directory"),
            ("ps2_analyzer executable", "analyzer", "exe"),
            ("ps2_recomp executable", "recompiler", "exe"),
            ("chdman executable", "chdman", "exe"),
            ("devkitPro folder", "devkitpro", "directory"),
            ("MSYS2 bash executable", "bash", "exe"),
            ("Pinned toolchain manifest", "manifest", "json"),
        )
        for row, (label, key, kind) in enumerate(rows):
            self._path_row(card, row, label, key, kind)
        ttk.Label(
            card,
            text="Run converter/setup_windows.ps1 once to download and build the exact PS2Recomp commit. "
            "Install devkitPro's wiiu-dev group separately. CHD input also needs MAME's chdman.",
            style="Card.TLabel",
            wraplength=850,
        ).grid(row=len(rows), column=0, columnspan=3, sticky="w", pady=(18, 10))
        ttk.Button(card, text="Auto-detect tools", command=self._auto_detect).grid(
            row=len(rows) + 1, column=1, sticky="w"
        )

    def _build_logs(self, parent):
        parent.rowconfigure(1, weight=1)
        parent.columnconfigure(0, weight=1)
        ttk.Label(parent, text="Result / coverage summary").grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.result = tk.Text(parent, height=13, wrap="word", bg="#18212d", fg="#dce6f2", insertbackground="#ffffff", borderwidth=0)
        self.result.grid(row=1, column=0, sticky="nsew")
        ttk.Label(parent, text="Tool output (private local logs may contain game paths/function names)").grid(
            row=2, column=0, sticky="w", pady=(14, 6)
        )
        self.log = tk.Text(parent, height=22, wrap="none", bg="#0a0e13", fg="#b8c8d8", borderwidth=0, font=("Consolas", 9))
        self.log.grid(row=3, column=0, sticky="nsew")
        parent.rowconfigure(3, weight=2)
        self.result.configure(state="disabled")
        self.log.configure(state="disabled")

    def _browse(self, key: str, kind: str):
        if kind == "directory":
            value = filedialog.askdirectory()
        else:
            types = {
                "image": [("PS2 disc images", "*.iso *.chd"), ("All files", "*.*")],
                "toml": [("TOML configuration", "*.toml"), ("All files", "*.*")],
                "bios": [("PS2 BIOS dump", "*.bin *.rom"), ("All files", "*.*")],
                "json": [("JSON manifest", "*.json"), ("All files", "*.*")],
                "exe": [("Executable", "*.exe"), ("All files", "*.*")],
            }
            value = filedialog.askopenfilename(filetypes=types.get(kind, [("All files", "*.*")]))
        if value:
            self.vars[key].set(value)
            if key == "input" and not self.vars["output"].get():
                self.vars["output"].set(str(Path(value).resolve().parent / "Gekko2-Output"))

    def _auto_detect(self, initial: bool = False):
        root_text = self.vars["root"].get()
        root = Path(root_text) if root_text else None
        detected = Toolchain.discover(root)
        values = {
            "root": detected.gekko2_root,
            "analyzer": detected.analyzer,
            "recompiler": detected.recompiler,
            "chdman": detected.chdman,
            "devkitpro": detected.devkitpro,
            "bash": detected.bash,
            "manifest": detected.manifest,
        }
        for key, value in values.items():
            if value and (initial or not self.vars[key].get()):
                self.vars[key].set(str(value))
        if not initial:
            self.status.set("Tool auto-detection finished; verify each path before converting.")

    def _load_settings(self):
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            for key in self.vars:
                if data.get(key):
                    self.vars[key].set(data[key])
            self.keep_work.set(bool(data.get("keep_work", True)))
        except (OSError, ValueError, TypeError):
            pass

    def _save_settings(self):
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            data = {key: variable.get() for key, variable in self.vars.items()}
            data["keep_work"] = self.keep_work.get()
            self.settings_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _toolchain(self) -> Toolchain:
        def optional(key: str):
            value = self.vars[key].get().strip()
            return Path(value) if value else None
        return Toolchain(
            gekko2_root=Path(self.vars["root"].get()).resolve(),
            analyzer=optional("analyzer"),
            recompiler=optional("recompiler"),
            chdman=optional("chdman"),
            devkitpro=optional("devkitpro"),
            bash=optional("bash"),
            manifest=optional("manifest"),
        )

    def _start(self, inspect_only: bool):
        if self.worker and self.worker.is_alive():
            return
        if not self.vars["input"].get().strip() or not self.vars["output"].get().strip():
            messagebox.showerror("Missing input", "Select a PS2 disc and an output folder.")
            return
        if not self.vars["root"].get().strip():
            messagebox.showerror("Missing source", "Select the Gekko2 source folder on the Toolchain tab.")
            return
        self._save_settings()
        self._clear_text(self.log)
        self._clear_text(self.result)
        self.progress["value"] = 0
        self.stage.set("Inspecting" if inspect_only else "Converting")
        self.status.set("Starting a new private conversion job…")
        self.last_report = {}
        self.open_button.configure(state="disabled")
        self.inspect_button.configure(state="disabled")
        self.convert_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        options = ConversionOptions(
            input_image=Path(self.vars["input"].get()),
            output_root=Path(self.vars["output"].get()),
            toolchain=self._toolchain(),
            bios=Path(self.vars["bios"].get()) if self.vars["bios"].get().strip() else None,
            recomp_config=Path(self.vars["config"].get()) if self.vars["config"].get().strip() else None,
            inspect_only=inspect_only,
            keep_intermediates=self.keep_work.get(),
        )
        self.pipeline = ConverterPipeline(options, lambda event: self.events.put(("event", event)))
        self.worker = threading.Thread(target=self._work, daemon=True)
        self.worker.start()

    def _work(self):
        try:
            report = self.pipeline.run()
            self.events.put(("done", report))
        except Exception as error:
            self.events.put(("done", {"status": "failed", "error": {"message": str(error)}}))

    def _cancel(self):
        if self.pipeline:
            self.status.set("Cancelling and stopping the active tool process…")
            self.cancel_button.configure(state="disabled")
            self.pipeline.cancel()

    @staticmethod
    def _append(widget: tk.Text, text: str):
        widget.configure(state="normal")
        widget.insert("end", text)
        widget.see("end")
        widget.configure(state="disabled")

    @staticmethod
    def _clear_text(widget: tk.Text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.configure(state="disabled")

    def _show_result(self, report: dict):
        lines = [f"Status: {report.get('status', 'unknown')}"]
        if report.get("disc"):
            lines.append(f"Boot: {report['disc'].get('boot_record')}")
        if report.get("elf"):
            lines.append(
                f"ELF: {report['elf'].get('executable_bytes', 0):,} executable bytes; "
                f"{report['elf'].get('function_symbols', 0)} function symbols"
            )
        if report.get("coverage"):
            lines.append(
                f"Coverage: {report['coverage'].get('functions_lowered', 0)}/"
                f"{report['coverage'].get('functions_discovered', 0)} functions lowered"
            )
        if report.get("error"):
            lines.append(f"{report['error'].get('code', 'ERROR')}: {report['error'].get('message', '')}")
        coverage_path = report.get("coverage_report")
        if coverage_path and Path(coverage_path).is_file():
            try:
                coverage = json.loads(Path(coverage_path).read_text(encoding="utf-8"))
                lines.append(f"Coverage issues: {len(coverage.get('failures', []))}")
                for failure in coverage.get("failures", [])[:100]:
                    lines.append(
                        f"• {failure.get('function', '?')} [{failure.get('stage', '?')}]: "
                        f"{failure.get('reason', 'rejected')}"
                    )
                if len(coverage.get("failures", [])) > 100:
                    lines.append("… see the private coverage-report.json for the remaining issues")
            except (OSError, ValueError):
                pass
        if report.get("export_directory"):
            lines.append(f"Package: {report['export_directory']}")
        lines.append("Cemu execution verified: no")
        lines.append("Wii U execution verified: no")
        self._clear_text(self.result)
        self._append(self.result, "\n".join(lines) + "\n")

    def _poll(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "event":
                    event: PipelineEvent = payload
                    self.progress["value"] = event.percent
                    self.stage.set(event.stage.capitalize())
                    if event.log:
                        self._append(self.log, event.message + "\n")
                    else:
                        self.status.set(event.message)
                        self._append(self.log, f"[{event.stage}] {event.message}\n")
                else:
                    self.last_report = payload
                    self._show_result(payload)
                    self.inspect_button.configure(state="normal")
                    self.convert_button.configure(state="normal")
                    self.cancel_button.configure(state="disabled")
                    self.stage.set(payload.get("status", "finished").replace("_", " ").capitalize())
                    if payload.get("export_directory"):
                        self.open_button.configure(state="normal")
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _open_output(self):
        value = self.last_report.get("export_directory") or self.vars["output"].get()
        if not value:
            return
        try:
            if os.name == "nt":
                os.startfile(value)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", value])
            else:
                subprocess.Popen(["xdg-open", value])
        except OSError as error:
            messagebox.showerror("Open output", str(error))

    def _close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("Conversion active", "Cancel the active conversion and close?"):
                return
            self._cancel()
        self._save_settings()
        self.destroy()


def main():
    app = ConverterGui()
    app.mainloop()


if __name__ == "__main__":
    main()
