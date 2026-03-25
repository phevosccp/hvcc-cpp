# Heavy Compiler Collection
# Copyright (C) 2025 Wasted Audio
#
# SPDX-License-Identifier: GPL-3.0-only

"""Simple GUI tool for compiling Pure Data patches to Audiokinetic Wwise plugins."""

import os
import platform
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from hvcc.compiler import compile_dataflow


_PLATFORM = platform.system()

_PLATFORM_CHOICES = (
    ["Windows_vc170", "Windows_vc160", "Linux"]
    if _PLATFORM == "Windows"
    else ["Linux", "Windows_vc170", "Windows_vc160"]
)

_TOOLSET_MAP = {
    "Windows_vc170": "vc170",
    "Windows_vc160": "vc160",
    "Linux": "linux",
}


def _detect_wwise_root() -> str:
    """Return WWISEROOT from env if it looks like a valid Wwise installation."""
    for var in ("WWISEROOT", "WWISESDK"):
        val = os.environ.get(var, "").strip()
        if var == "WWISESDK" and val:
            # WWISESDK points to SDK subdir — back up one level
            val = os.path.dirname(val)
        if val and os.path.isfile(os.path.join(val, "Scripts", "Build", "Plugins", "wp.py")):
            return val
    return ""


def _run_wp(wwise_root: str, out_dir: str, platform_name: str, toolset: str,
            config: str, version: str, log: "callable") -> bool:
    """Run wp.py premake + build steps. Returns True on success."""
    wp = os.path.join(wwise_root, "Scripts", "Build", "Plugins", "wp.py")
    if not os.path.isfile(wp):
        log(f"ERROR: wp.py not found at {wp}\n", "error")
        return False

    python = sys.executable
    wwise_dir = os.path.join(out_dir, "wwise")

    steps: list[tuple[str, list[str]]] = [
        ("premake Authoring", [python, wp, "premake", "Authoring"]),
        (f"premake {platform_name}", [python, wp, "premake", platform_name]),
        (
            "build Authoring",
            [python, wp, "build", "-c", config, "-x", "x64", "-t", toolset, "Authoring"],
        ),
        (
            f"build {platform_name}",
            [python, wp, "build", "-c", config, "-x", "x64", "-t", toolset, platform_name],
        ),
    ]

    if version:
        steps += [
            ("package Authoring", [python, wp, "package", "--version", version, "Authoring"]),
            (f"package {platform_name}", [python, wp, "package", "--version", version, platform_name]),
            ("generate-bundle", [python, wp, "generate-bundle", "--version", version]),
        ]

    for label, cmd in steps:
        log(f"\n--- {label} ---\n", "info")
        try:
            proc = subprocess.run(cmd, cwd=wwise_dir, capture_output=True, text=True)
            if proc.stdout:
                log(proc.stdout)
            if proc.stderr:
                log(proc.stderr)
            if proc.returncode != 0:
                log(f"ERROR: '{label}' exited with code {proc.returncode}\n", "error")
                return False
        except Exception as e:
            log(f"ERROR running wp.py: {e}\n", "error")
            return False

    return True


def _detect_wwise_version(branch_root: str) -> str:
    vendor_wwise = os.path.join(branch_root, "vendor", "wwise")
    if os.path.isdir(vendor_wwise):
        versions = sorted([
            d for d in os.listdir(vendor_wwise)
            if os.path.isdir(os.path.join(vendor_wwise, d))
        ])
        if versions:
            return versions[-1]
    return ""


class CollapsibleFrame(ttk.Frame):
    def __init__(self, parent, label: str, **kwargs):
        super().__init__(parent, **kwargs)
        self._open = tk.BooleanVar(value=False)
        self._label = label
        self._toggle_btn = ttk.Button(self, text=f"▶  {label}", command=self._toggle,
                                      style="Toolbutton")
        self._toggle_btn.pack(fill=tk.X, anchor=tk.W)
        self._content = ttk.Frame(self)

    def _toggle(self):
        if self._open.get():
            self._content.pack_forget()
            self._open.set(False)
            self._toggle_btn.configure(text=f"▶  {self._label}")
        else:
            self._content.pack(fill=tk.X, padx=(16, 0), pady=(2, 0))
            self._open.set(True)
            self._toggle_btn.configure(text=f"▼  {self._label}")

    @property
    def content(self) -> ttk.Frame:
        return self._content


class Pd2WwiseApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("pd2wwise — Heavy Wwise Compiler")
        self.resizable(True, True)
        self.minsize(640, 540)

        self._running = False
        self._last_plugins_dir: str = ""
        self._build_ui()

    # UI
    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}

        form = ttk.Frame(self)
        form.pack(fill=tk.X, padx=12, pady=(12, 0))
        form.columnconfigure(1, weight=1)

        row = 0

        # PD file
        ttk.Label(form, text="PD patch:").grid(row=row, column=0, sticky=tk.W, **pad)
        self._pd_var = tk.StringVar()
        ttk.Entry(form, textvariable=self._pd_var).grid(row=row, column=1, sticky=tk.EW, **pad)
        ttk.Button(form, text="Browse…", command=self._browse_pd).grid(row=row, column=2, **pad)
        row += 1

        # Plugin name
        ttk.Label(form, text="Plugin name:").grid(row=row, column=0, sticky=tk.W, **pad)
        self._name_var = tk.StringVar(value="heavy")
        ttk.Entry(form, textvariable=self._name_var).grid(row=row, column=1, sticky=tk.EW, **pad)
        row += 1

        ttk.Separator(form, orient=tk.HORIZONTAL).grid(
            row=row, column=0, columnspan=3, sticky=tk.EW, padx=8, pady=8)
        row += 1

        # Wwise installation (always used for building)
        detected = _detect_wwise_root()
        self._wwise_root_var = tk.StringVar(value=detected)

        ttk.Label(form, text="Wwise installation:").grid(row=row, column=0, sticky=tk.W, **pad)
        ttk.Entry(form, textvariable=self._wwise_root_var).grid(row=row, column=1, sticky=tk.EW, **pad)
        ttk.Button(form, text="Browse…", command=self._browse_wwise_root).grid(row=row, column=2, **pad)
        row += 1

        # Warning if not auto-detected
        self._wwise_warn_lbl = ttk.Label(
            form,
            text="⚠  WWISEROOT not detected. Browse to your Wwise installation or install Wwise first.",
            foreground="orange",
        )
        if not detected:
            self._wwise_warn_lbl.grid(row=row, column=0, columnspan=3, sticky=tk.W, padx=8)
        row += 1

        # Keep warning visibility in sync with field
        self._wwise_root_var.trace_add("write", lambda *_: self._update_wwise_warn())

        ttk.Separator(form, orient=tk.HORIZONTAL).grid(
            row=row, column=0, columnspan=3, sticky=tk.EW, padx=8, pady=8)
        row += 1

        # Install target radios
        ttk.Label(form, text="Install to:").grid(row=row, column=0, sticky=tk.NW, **pad)

        target_frame = ttk.Frame(form)
        target_frame.grid(row=row, column=1, columnspan=2, sticky=tk.EW)
        target_frame.columnconfigure(1, weight=1)
        row += 1

        self._target_mode = tk.StringVar(value="standalone")

        ttk.Radiobutton(
            target_frame, text="Standalone Wwise (same as build installation)",
            variable=self._target_mode, value="standalone",
            command=self._on_target_change,
        ).grid(row=0, column=0, columnspan=3, sticky=tk.W, padx=4, pady=(0, 4))

        ttk.Radiobutton(
            target_frame, text="Branch Root",
            variable=self._target_mode, value="branch",
            command=self._on_target_change,
        ).grid(row=1, column=0, columnspan=3, sticky=tk.W, padx=4, pady=(0, 2))

        self._branch_var = tk.StringVar()
        self._branch_entry = ttk.Entry(target_frame, textvariable=self._branch_var)
        self._branch_entry.grid(row=2, column=1, sticky=tk.EW, padx=(24, 4), pady=2)
        self._branch_browse_btn = ttk.Button(target_frame, text="Browse…", command=self._browse_branch)
        self._branch_browse_btn.grid(row=2, column=2, padx=4, pady=2)

        # Platform
        ttk.Separator(form, orient=tk.HORIZONTAL).grid(
            row=row, column=0, columnspan=3, sticky=tk.EW, padx=8, pady=8)
        row += 1

        ttk.Label(form, text="Platform:").grid(row=row, column=0, sticky=tk.W, **pad)
        self._platform_var = tk.StringVar(value=_PLATFORM_CHOICES[0])
        ttk.Combobox(
            form, textvariable=self._platform_var, values=_PLATFORM_CHOICES,
            state="readonly", width=20,
        ).grid(row=row, column=1, sticky=tk.W, **pad)
        row += 1

        # Advanced
        ttk.Separator(form, orient=tk.HORIZONTAL).grid(
            row=row, column=0, columnspan=3, sticky=tk.EW, padx=8, pady=8)
        row += 1

        adv_outer = ttk.Frame(form)
        adv_outer.grid(row=row, column=0, columnspan=3, sticky=tk.EW)

        self._adv = CollapsibleFrame(adv_outer, "Advanced options")
        self._adv.pack(fill=tk.X)

        adv = self._adv.content
        adv.columnconfigure(1, weight=1)

        self._source_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(adv, text="Generate C++ source only (skip build)",
                        variable=self._source_only_var).grid(
            row=0, column=0, columnspan=3, sticky=tk.W, padx=8, pady=2)

        ttk.Label(adv, text="Build config:").grid(row=1, column=0, sticky=tk.W, padx=8, pady=2)
        self._config_var = tk.StringVar(value="Release")
        ttk.Combobox(adv, textvariable=self._config_var, values=["Release", "Debug"],
                     state="readonly", width=18).grid(row=1, column=1, sticky=tk.W, padx=8, pady=2)

        ttk.Label(adv, text="Version (pkg):").grid(row=2, column=0, sticky=tk.W, padx=8, pady=2)
        self._version_var = tk.StringVar(value="")
        ttk.Entry(adv, textvariable=self._version_var, width=20).grid(
            row=2, column=1, sticky=tk.W, padx=8, pady=2)
        ttk.Label(adv, text="leave blank to skip packaging").grid(row=2, column=2, sticky=tk.W)

        ttk.Label(adv, text="Search paths:").grid(row=3, column=0, sticky=tk.W, padx=8, pady=2)
        self._search_var = tk.StringVar()
        ttk.Entry(adv, textvariable=self._search_var).grid(
            row=3, column=1, sticky=tk.EW, padx=8, pady=2)
        ttk.Button(adv, text="Add…", command=self._add_search_path).grid(row=3, column=2, padx=8)

        # Buttons
        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill=tk.X, padx=12, pady=8)

        self._compile_btn = ttk.Button(
            btn_frame, text="Build Wwise Plugin", command=self._start_compile)
        self._compile_btn.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btn_frame, text="Clear Log", command=self._clear_log).pack(side=tk.LEFT)
        self._open_btn = ttk.Button(
            btn_frame, text="Open Plugins Folder", command=self._open_plugins_folder)
        self._open_btn.pack(side=tk.RIGHT)

        # Log
        ttk.Label(self, text="Output:").pack(anchor=tk.W, padx=12)
        self._log = scrolledtext.ScrolledText(self, state=tk.DISABLED, font=("Consolas", 9))
        self._log.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))
        self._log.tag_config("error", foreground="red")
        self._log.tag_config("warning", foreground="orange")
        self._log.tag_config("ok", foreground="green")
        self._log.tag_config("info", foreground="gray")

        self._on_target_change()

    # Event handlers
    def _update_wwise_warn(self) -> None:
        path = self._wwise_root_var.get().strip()
        wp = os.path.join(path, "Scripts", "Build", "Plugins", "wp.py")
        if path and os.path.isfile(wp):
            self._wwise_warn_lbl.grid_remove()
        else:
            self._wwise_warn_lbl.grid()

    def _on_target_change(self) -> None:
        is_branch = self._target_mode.get() == "branch"
        state = tk.NORMAL if is_branch else tk.DISABLED
        self._branch_entry.configure(state=state)
        self._branch_browse_btn.configure(state=state)

    def _browse_pd(self) -> None:
        path = filedialog.askopenfilename(
            title="Select PD patch",
            filetypes=[("Pure Data patch", "*.pd"), ("All files", "*.*")],
        )
        if path:
            self._pd_var.set(path)
            if not self._name_var.get() or self._name_var.get() == "heavy":
                self._name_var.set(os.path.splitext(os.path.basename(path))[0])

    def _browse_wwise_root(self) -> None:
        path = filedialog.askdirectory(title="Select Wwise installation folder")
        if path:
            self._wwise_root_var.set(path)

    def _browse_branch(self) -> None:
        path = filedialog.askdirectory(title="Select branch root")
        if path:
            self._branch_var.set(path)

    def _add_search_path(self) -> None:
        path = filedialog.askdirectory(title="Add search path")
        if path:
            current = self._search_var.get()
            self._search_var.set(f"{current}{os.pathsep}{path}" if current else path)

    def _clear_log(self) -> None:
        self._log.configure(state=tk.NORMAL)
        self._log.delete("1.0", tk.END)
        self._log.configure(state=tk.DISABLED)

    def _open_plugins_folder(self) -> None:
        path = self._last_plugins_dir
        if not path or not os.path.isdir(path):
            messagebox.showinfo("pd2wwise", "No plugins folder available yet. Build first.")
            return
        if _PLATFORM == "Windows":
            os.startfile(path)
        elif _PLATFORM == "Darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])

    # Build
    def _start_compile(self) -> None:
        if self._running:
            return

        pd_path = self._pd_var.get().strip()
        name = self._name_var.get().strip() or "heavy"
        wwise_root = self._wwise_root_var.get().strip()
        source_only = self._source_only_var.get()

        if not pd_path:
            messagebox.showerror("pd2wwise", "Please select a PD patch file.")
            return
        if not os.path.isfile(pd_path):
            messagebox.showerror("pd2wwise", f"File not found:\n{pd_path}")
            return
        if not source_only:
            wp = os.path.join(wwise_root, "Scripts", "Build", "Plugins", "wp.py")
            if not wwise_root or not os.path.isfile(wp):
                messagebox.showerror(
                    "pd2wwise",
                    "Wwise installation not found.\n\n"
                    "Please browse to your Wwise installation folder, or install Wwise first.\n"
                    "Wwise can be downloaded from www.audiokinetic.com\n\n"
                    "Alternatively, enable 'Generate C++ source only' in Advanced options."
                )
                return
            if self._target_mode.get() == "branch" and not self._branch_var.get().strip():
                messagebox.showerror("pd2wwise", "Please select a branch root folder.")
                return

        search_raw = self._search_var.get().strip()
        search_paths = [p for p in search_raw.split(os.pathsep) if p] if search_raw else None

        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        out_dir = os.path.join(appdata, "pd2wwise", name)

        self._running = True
        self._compile_btn.configure(state=tk.DISABLED)
        self._clear_log()

        threading.Thread(
            target=self._compile_thread,
            args=(pd_path, out_dir, name, search_paths, source_only, wwise_root),
            daemon=True,
        ).start()

    def _compile_thread(self, pd_path: str, out_dir: str, name: str,
                        search_paths: "list | None", source_only: bool,
                        wwise_root: str) -> None:
        self._log_write(f"Patch:  {pd_path}\n", "info")
        self._log_write(f"Name:   {name}\n\n", "info")

        # Clean workspace
        if os.path.isdir(out_dir):
            try:
                shutil.rmtree(out_dir)
            except Exception as e:
                self._log_write(f"Warning: could not clean workspace: {e}\n", "warning")

        try:
            results = compile_dataflow(
                in_path=pd_path,
                out_dir=out_dir,
                patch_name=name,
                search_paths=search_paths,
                generators=["wwise"],
                verbose=False,
            )
        except Exception as e:
            self._log_write(f"FATAL: {e}\n", "error")
            self._finish(success=False)
            return

        error_count = 0
        for stage, resp in results.root.items():
            if resp.notifs.has_error:
                for err in resp.notifs.errors:
                    error_count += 1
                    self._log_write(f"Error [{stage}]: {err.message}\n", "error")
                if not resp.notifs.errors and resp.notifs.exception:
                    error_count += 1
                    self._log_write(f"Error [{stage}]: {resp.notifs.exception}\n", "error")
            for warn in resp.notifs.warnings:
                self._log_write(f"Warning [{stage}]: {warn.message}\n", "warning")

        if error_count:
            self._log_write(f"\nGeneration failed ({error_count} error(s)).\n", "error")
            self._finish(success=False)
            return

        if source_only:
            self._log_write(f"\nC++ source generated at: {os.path.join(out_dir, 'wwise')}\n", "ok")
            self._finish(success=True)
            return

        self._log_write("\nC++ source ready. Starting build…\n", "info")

        platform_name = self._platform_var.get()
        toolset = _TOOLSET_MAP.get(platform_name, "vc170")
        config = self._config_var.get()
        version = self._version_var.get().strip()

        ok = _run_wp(wwise_root, out_dir, platform_name, toolset, config, version, self._log_write)

        if ok:
            standalone_plugins = os.path.join(
                wwise_root, "Authoring", "x64", "Release", "bin", "Plugins")

            if self._target_mode.get() == "branch":
                branch = self._branch_var.get().strip()
                branch_plugins = os.path.join(
                    branch, "carbon", "tools", "audiotools",
                    "Authoring", "x64", "Release", "bin", "Plugins")
                self._copy_to_branch(name, standalone_plugins, branch_plugins)
                self._last_plugins_dir = branch_plugins
            else:
                self._last_plugins_dir = standalone_plugins

            self._log_write("\nInstalled binaries:\n", "info")
            plugins_dir = self._last_plugins_dir
            if os.path.isdir(plugins_dir):
                for f in sorted(os.listdir(plugins_dir)):
                    if name.lower() in f.lower() and f.lower().endswith((".dll", ".xml")):
                        self._log_write(f"  {os.path.join(plugins_dir, f)}\n", "ok")

        self._finish(success=ok)

    def _copy_to_branch(self, name: str, src_dir: str, dst_dir: str) -> None:
        if not os.path.isdir(src_dir):
            self._log_write(f"ERROR: source plugins dir not found: {src_dir}\n", "error")
            return
        os.makedirs(dst_dir, exist_ok=True)
        copied = 0
        for f in os.listdir(src_dir):
            if name.lower() in f.lower():
                src = os.path.join(src_dir, f)
                dst = os.path.join(dst_dir, f)
                try:
                    shutil.copy2(src, dst)
                    copied += 1
                    self._log_write(f"Copied: {dst}\n", "info")
                except Exception as e:
                    self._log_write(f"ERROR copying {f}: {e}\n", "error")
        if copied == 0:
            self._log_write(f"Warning: no files matching '{name}' found in {src_dir}\n", "warning")

    def _finish(self, success: bool) -> None:
        self._running = False
        self.after(0, lambda: self._compile_btn.configure(state=tk.NORMAL))
        if success:
            self._log_write("\nDone.\n", "ok")

    def _log_write(self, text: str, tag: str = "") -> None:
        def _append():
            self._log.configure(state=tk.NORMAL)
            if tag:
                self._log.insert(tk.END, text, tag)
            else:
                self._log.insert(tk.END, text)
            self._log.see(tk.END)
            self._log.configure(state=tk.DISABLED)
        self.after(0, _append)


def main() -> None:
    app = Pd2WwiseApp()
    app.mainloop()


if __name__ == "__main__":
    main()
