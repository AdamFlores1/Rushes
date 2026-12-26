"""Rushes GUI — point at a footage folder and an output folder, click Run.

Uses the project's Python 3.13 venv so it never falls back to the unsupported
system Python 3.15. All it needs from you is an input folder and an output
folder; everything else uses the engine's defaults.

The GUI is a thin wrapper around engine/video_merger.py and never reimplements
its manifest, part-naming, or incremental logic. It only:

  * runs a deep verify pass first when "Deep verify" is checked, then merges
    if the clips are clean;
  * reports success only when the engine actually wrote output part file(s);
  * lets you cancel a running job and warns before closing mid-merge;
  * streams engine output promptly, collapses progress-bar noise into a
    percentage, and uses UTF-8 so non-ASCII filenames display correctly.
"""

import codecs
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(SCRIPT_DIR, "engine", "video_merger.py")
VENV_PYTHON = os.path.join(SCRIPT_DIR, ".venv", "Scripts", "python.exe")

SUPPORTED_OUTPUT_EXTENSIONS = (".mp4", ".mov", ".mkv", ".avi")
DEFAULT_OUTPUT_NAME = "merged.mp4"
MANIFEST_SUFFIX = ".manifest.json"

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
PROGRESS_RE = re.compile(r"\d+%\s*\|")
PERCENT_RE = re.compile(r"(\d+)%")
WRITING_RE = re.compile(r"^Writing (.+?) \(\d+ clips\):$")


def _split_lines(buffer):
    """Split decoded text on CR, LF, or CRLF; return (complete_lines, remainder)."""
    lines = []
    start = 0
    i = 0
    n = len(buffer)
    while i < n:
        ch = buffer[i]
        if ch == "\n":
            lines.append(buffer[start:i])
            i += 1
            start = i
        elif ch == "\r":
            lines.append(buffer[start:i])
            i += 1
            if i < n and buffer[i] == "\n":
                i += 1
            start = i
        else:
            i += 1
    return lines, buffer[start:]


def _child_env():
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _existing_outputs(folder):
    """Output names that `folder` holds merge manifests for, most recently used first."""
    found = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.name.endswith(MANIFEST_SUFFIX):
                    continue
                try:
                    with open(entry.path, encoding="utf-8") as handle:
                        parts = json.load(handle)["parts"]
                    ext = os.path.splitext(next(iter(parts.values()))["filename"])[1]
                    found.append((entry.stat().st_mtime, entry.name[: -len(MANIFEST_SUFFIX)] + ext))
                except (OSError, ValueError, LookupError, TypeError, AttributeError, StopIteration):
                    continue
    except OSError:
        pass
    return [name for _, name in sorted(found, reverse=True)]


class RushesGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Rushes — Video Merger")
        self.root.geometry("780x600")

        self.input_dir = tk.StringVar()
        self.output_dir = tk.StringVar()
        self.output_name = tk.StringVar(value=DEFAULT_OUTPUT_NAME)
        self._suggested_name = DEFAULT_OUTPUT_NAME
        self.output_dir.trace_add("write", self._suggest_output_name)
        self.recursive = tk.BooleanVar(value=False)
        self.verify = tk.BooleanVar(value=False)
        self.max_seconds = tk.StringVar(value="1200")
        self.status_var = tk.StringVar(value="Ready")

        self._queue = queue.Queue()
        self._running = False
        self._closing = False
        self._cancel_requested = False
        self._proc = None
        self._written_parts = []
        self._active_phase = ""
        self._latest_progress = None
        self._last_progress_shown = None

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(50, self._poll_queue)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        frame = ttk.Frame(self.root, padding="12")
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Footage folder (input):").grid(
            row=0, column=0, sticky=tk.W, pady=(0, 6)
        )
        ttk.Entry(frame, textvariable=self.input_dir, width=60).grid(
            row=0, column=1, sticky=tk.W + tk.E, padx=6, pady=(0, 6)
        )
        ttk.Button(frame, text="Browse…", command=self._browse_input).grid(
            row=0, column=2, pady=(0, 6)
        )

        ttk.Label(frame, text="Output folder (ending folder):").grid(
            row=1, column=0, sticky=tk.W, pady=(0, 6)
        )
        ttk.Entry(frame, textvariable=self.output_dir, width=60).grid(
            row=1, column=1, sticky=tk.W + tk.E, padx=6, pady=(0, 6)
        )
        ttk.Button(frame, text="Browse…", command=self._browse_output).grid(
            row=1, column=2, pady=(0, 6)
        )

        ttk.Label(frame, text="Output file name:").grid(
            row=2, column=0, sticky=tk.W, pady=(0, 12)
        )
        ttk.Entry(frame, textvariable=self.output_name, width=60).grid(
            row=2, column=1, sticky=tk.W + tk.E, padx=6, pady=(0, 12)
        )

        opts = ttk.LabelFrame(frame, text="Options", padding="8")
        opts.grid(row=3, column=0, columnspan=3, sticky=tk.W + tk.E, pady=(0, 12))

        ttk.Checkbutton(
            opts, text="Include subfolders", variable=self.recursive
        ).grid(row=0, column=0, sticky=tk.W, padx=(0, 16))
        ttk.Checkbutton(
            opts,
            text="Deep verify inputs before merging (fully decodes every clip first)",
            variable=self.verify,
        ).grid(row=0, column=1, sticky=tk.W)

        ttk.Label(opts, text="Max seconds per part:").grid(
            row=1, column=0, sticky=tk.W, pady=(8, 0)
        )
        ttk.Entry(opts, textvariable=self.max_seconds, width=10).grid(
            row=1, column=1, sticky=tk.W, padx=6, pady=(8, 0)
        )

        # ---- buttons + status
        buttons = ttk.Frame(frame)
        buttons.grid(row=4, column=0, columnspan=3, sticky=tk.W + tk.E, pady=(0, 8))
        self.run_btn = ttk.Button(buttons, text="Run", command=self._run_merge)
        self.run_btn.pack(side=tk.LEFT)
        self.cancel_btn = ttk.Button(
            buttons, text="Cancel", command=self._cancel_clicked, state="disabled"
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(8, 0))
        ttk.Label(buttons, textvariable=self.status_var).pack(
            side=tk.LEFT, padx=(16, 0)
        )

        ttk.Label(frame, text="Log:").grid(row=5, column=0, sticky=tk.W, pady=(0, 4))
        self.log = tk.Text(frame, height=16, wrap=tk.WORD, state="disabled")
        self.log.grid(
            row=6, column=0, columnspan=3, sticky=tk.W + tk.E + tk.N + tk.S, pady=(0, 6)
        )
        scroll = ttk.Scrollbar(frame, command=self.log.yview)
        scroll.grid(row=6, column=3, sticky=tk.N + tk.S)
        self.log.configure(yscrollcommand=scroll.set)

        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(6, weight=1)

    # ------------------------------------------------------------------ helpers
    def _browse_input(self):
        d = filedialog.askdirectory(title="Select footage folder")
        if d:
            self.input_dir.set(d)

    def _browse_output(self):
        d = filedialog.askdirectory(title="Select output folder")
        if d:
            self.output_dir.set(d)

    def _suggest_output_name(self, *_):
        """Follow the series the output folder already holds, unless a name was typed."""
        if self.output_name.get() != self._suggested_name:
            return
        known = _existing_outputs(self.output_dir.get().strip())
        self._suggested_name = known[0] if known else DEFAULT_OUTPUT_NAME
        self.output_name.set(self._suggested_name)

    def _confirm_series(self, outd, name):
        """
        A new name starts over: the engine only skips clips listed in that name's
        manifest. Ask before doing that beside an existing series.
        Returns the name to use, or None to not run.
        """
        known = _existing_outputs(outd)
        wanted = os.path.normcase(os.path.splitext(name)[0])
        if not known or any(os.path.normcase(os.path.splitext(k)[0]) == wanted for k in known):
            return name
        answer = messagebox.askyesnocancel(
            "Different output name",
            f"This folder already has merged videos named '{known[0]}'.\n"
            f"Using '{name}' merges every clip again.\n\n"
            f"Yes: add only the new clips to '{known[0]}'\n"
            f"No: start '{name}' anyway",
            parent=self.root,
        )
        if answer is None:
            return None
        if not answer:
            return name
        self.output_name.set(known[0])
        return known[0]

    def _append_log(self, text):
        self.log.configure(state="normal")
        self.log.insert(tk.END, text + "\n")
        self.log.see(tk.END)
        self.log.configure(state="disabled")

    def _clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", tk.END)
        self.log.configure(state="disabled")

    def _python_exe(self):
        return VENV_PYTHON if os.path.exists(VENV_PYTHON) else sys.executable

    # ------------------------------------------------------------------ validation / run
    def _validate_inputs(self):
        inp = self.input_dir.get().strip()
        outd = self.output_dir.get().strip()
        name = self.output_name.get().strip() or DEFAULT_OUTPUT_NAME
        max_s = self.max_seconds.get().strip() or "1200"

        if not inp:
            messagebox.showerror("Error", "Please choose a footage folder.", parent=self.root)
            return None
        if not outd:
            messagebox.showerror("Error", "Please choose an output folder.", parent=self.root)
            return None
        if not os.path.isdir(inp):
            messagebox.showerror("Error", f"Input folder not found:\n{inp}", parent=self.root)
            return None
        if not os.path.isdir(outd):
            messagebox.showerror("Error", f"Output folder not found:\n{outd}", parent=self.root)
            return None

        _, ext = os.path.splitext(name)
        if ext and ext.lower() not in SUPPORTED_OUTPUT_EXTENSIONS:
            messagebox.showerror(
                "Error",
                f"Unsupported output extension '{ext}'.\n"
                f"Supported: {', '.join(SUPPORTED_OUTPUT_EXTENSIONS)}",
                parent=self.root,
            )
            return None

        try:
            max_val = int(max_s)
        except ValueError:
            max_val = None
        if max_val is None or max_val < 1 or str(max_val) != max_s.lstrip("+"):
            messagebox.showerror(
                "Error",
                "Max seconds per part must be a positive whole number (for example 1200).",
                parent=self.root,
            )
            return None

        return os.path.abspath(inp), os.path.abspath(outd), name, max_val

    def _run_merge(self):
        if self._running:
            return
        validated = self._validate_inputs()
        if validated is None:
            return
        inp, outd, name, max_val = validated
        name = self._confirm_series(outd, name)
        if name is None:
            return
        out_path = os.path.join(outd, name)

        self._run_input = inp
        self._run_output = outd
        self._run_out_path = out_path
        self._run_verify = bool(self.verify.get())
        self._run_recursive = bool(self.recursive.get())
        self._run_max_seconds = max_val

        self._clear_log()
        self._cancel_requested = False
        self._written_parts = []
        self._active_phase = ""
        self._latest_progress = None
        self._last_progress_shown = None
        self._running = True
        self.run_btn.state(["disabled"])
        self.cancel_btn.state(["!disabled"])
        self.status_var.set("Starting…")

        threading.Thread(target=self._worker, daemon=True).start()

    # ------------------------------------------------------------------ worker thread
    def _post(self, kind, payload=None):
        self._queue.put((kind, payload))

    def _spawn(self, cmd):
        if self._cancel_requested:
            return None
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            cwd=SCRIPT_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            env=_child_env(),
            **kwargs,
        )
        self._proc = proc
        if self._cancel_requested and proc.poll() is None:
            self._terminate_process(proc)
        return proc

    def _handle_raw_line(self, phase, raw_line, signals, written_parts):
        line = ANSI_RE.sub("", raw_line).rstrip()
        stripped = line.strip()
        if not stripped:
            return
        if PROGRESS_RE.search(line):
            match = PERCENT_RE.search(line)
            if match and phase == "Merging":
                self._latest_progress = (phase, int(match.group(1)))
            return
        if "No video files found" in line:
            signals.add("no_video_files")
        if "Nothing new to merge" in line:
            signals.add("nothing_new")
        match = WRITING_RE.match(stripped)
        if match:
            path = match.group(1)
            if not os.path.isabs(path):
                path = os.path.join(self._run_output, path)
            written_parts.append(os.path.normpath(path))
        self._post("line", line)

    def _stream_process(self, proc, phase, signals, written_parts):
        """Read stdout/stderr bytes, split on CR and LF, forward lines promptly."""
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        buffer = ""
        fd = proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buffer += decoder.decode(chunk)
            lines, buffer = _split_lines(buffer)
            for raw_line in lines:
                self._handle_raw_line(phase, raw_line, signals, written_parts)
        buffer += decoder.decode(b"", final=True)
        if buffer:
            self._handle_raw_line(phase, buffer, signals, written_parts)
        try:
            proc.stdout.close()
        except Exception:
            pass
        return proc.wait()

    def _worker(self):
        try:
            result = self._run_pipeline()
        except Exception as exc:  # noqa: BLE001
            self._post("line", f"ERROR: {exc}")
            result = {"kind": "internal_error", "message": str(exc)}
        self._post("done", result)

    def _run_pipeline(self):
        python_exe = self._python_exe()
        inp = self._run_input

        if self._run_verify:
            self._post("phase", "Verifying")
            self._post("line", "=== Deep verify (full decode of every clip) ===")
            signals = set()
            written = []
            # Same folder options and target as the merge, so both see the same clips.
            cmd = [python_exe, "-u", ENGINE, "-d", inp, "-o", self._run_out_path, "--verify"]
            if self._run_recursive:
                cmd.append("-r")
            proc = self._spawn(cmd)
            if proc is None:
                return {"kind": "cancelled"}
            code = self._stream_process(proc, "Verifying", signals, written)
            self._proc = None
            if self._cancel_requested:
                return {"kind": "cancelled"}
            if code != 0:
                return {"kind": "verify_failed", "code": code}
            if "no_video_files" in signals:
                return {"kind": "no_files"}
            self._post("line", "")

        self._post("phase", "Merging")
        self._post("line", "=== Merge ===")
        cmd = [python_exe, "-u", ENGINE, "-d", inp, "-o", self._run_out_path]
        if self._run_recursive:
            cmd.append("-r")
        cmd += ["--max-part-seconds", str(self._run_max_seconds)]

        signals = set()
        written_parts = self._written_parts = []
        proc = self._spawn(cmd)
        if proc is None:
            return {"kind": "cancelled"}
        code = self._stream_process(proc, "Merging", signals, written_parts)
        self._proc = None
        if self._cancel_requested:
            self._discard_partials()
            # Parts committed before the cancel stay on disk; say so.
            return {"kind": "cancelled", "parts": [p for p in written_parts if os.path.isfile(p)]}
        if code != 0:
            return {"kind": "merge_failed", "code": code}
        if "no_video_files" in signals:
            return {"kind": "no_files"}
        if "nothing_new" in signals:
            return {"kind": "nothing_new"}
        if written_parts:
            missing = [p for p in written_parts if not os.path.isfile(p)]
            if missing:
                return {"kind": "missing_outputs", "missing": missing}
            return {"kind": "success", "parts": written_parts}
        return {"kind": "no_output", "code": code}

    # ------------------------------------------------------------------ cancel / close
    def _terminate_process(self, proc=None):
        proc = proc or self._proc
        if proc is None or proc.poll() is not None:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        else:
            try:
                proc.terminate()
            except Exception:
                pass

    def _discard_partials(self):
        """Delete the half-written files of this run's parts. Call once the engine is dead."""
        for part in self._written_parts:
            folder, name = os.path.split(part)
            root = os.path.splitext(name)[0]
            prefixes = (f"{root}.partial.", f"{root}.partialTEMP_MPY_")
            try:
                entries = os.listdir(folder)
            except OSError:
                continue
            for entry in entries:
                if entry.startswith(prefixes):
                    self._remove_when_released(os.path.join(folder, entry))

    @staticmethod
    def _remove_when_released(path):
        # Windows can keep a file locked for a moment after its writer is killed.
        for _ in range(30):
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(0.1)

    def _cancel_clicked(self):
        if not self._running:
            return
        self._cancel_requested = True
        self.status_var.set("Cancelling…")
        self._terminate_process()

    def _on_close(self):
        if self._running:
            if not messagebox.askyesno(
                "Merge in progress",
                "A merge is still running.\n\nCancel it and close Rushes?",
                parent=self.root,
            ):
                return
            self._closing = True
            self._cancel_requested = True
            proc = self._proc
            if proc is not None:
                self._terminate_process(proc)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            # The process exits with the window, so the worker thread can't do this.
            self._discard_partials()
            self.root.destroy()
        else:
            self.root.destroy()

    # ------------------------------------------------------------------ UI event loop
    def _poll_queue(self):
        if self._closing:
            return
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "line":
                    self._append_log(payload)
                elif kind == "phase":
                    self._active_phase = payload
                    self.status_var.set(f"{payload}…")
                elif kind == "done":
                    self._on_done(payload)
        except queue.Empty:
            pass

        progress = self._latest_progress
        if self._running and progress != self._last_progress_shown:
            self._last_progress_shown = progress
            if progress is not None:
                phase, pct = progress
                self.status_var.set(f"{phase}… {pct}%")

        if not self._closing:
            self.root.after(50, self._poll_queue)

    def _on_done(self, result):
        self._running = False
        self._proc = None
        self.run_btn.state(["!disabled"])
        self.cancel_btn.state(["disabled"])
        kind = result.get("kind")

        if kind == "success":
            parts = result["parts"]
            names = [os.path.basename(p) for p in parts]
            self._append_log("")
            self._append_log(f"Done — wrote {len(parts)} part(s): {', '.join(names)}")
            self.status_var.set("Done")
            messagebox.showinfo(
                "Merge complete",
                "Merge completed successfully.\n\nWritten file(s):\n" + "\n".join(names),
                parent=self.root,
            )
        elif kind == "verify_failed":
            self._append_log("")
            self._append_log(
                f"Deep verify failed (exit code {result.get('code')}); nothing was merged."
            )
            self.status_var.set("Verify failed")
            messagebox.showerror(
                "Deep verify failed",
                "One or more clips have decode problems. Nothing was merged.\n"
                "See the log above for which clip(s) failed.",
                parent=self.root,
            )
        elif kind == "no_files":
            self._append_log("")
            self._append_log("No video files found — nothing was merged.")
            self.status_var.set("No input clips")
            messagebox.showwarning(
                "No clips found",
                "No video files were found in the footage folder. Nothing was merged.",
                parent=self.root,
            )
        elif kind == "nothing_new":
            self._append_log("")
            self._append_log(
                "Nothing new to merge — all found clips are already covered by existing parts."
            )
            self.status_var.set("Nothing new")
            messagebox.showinfo(
                "Nothing new to merge",
                "All found clips are already included in existing parts.\n"
                "No new files were written.",
                parent=self.root,
            )
        elif kind == "merge_failed":
            self._append_log("")
            self._append_log(f"Merge failed (exit code {result.get('code')}).")
            self.status_var.set("Failed")
            messagebox.showerror(
                "Merge failed",
                f"The engine exited with code {result.get('code')}.\n"
                "See the log above for details.",
                parent=self.root,
            )
        elif kind == "missing_outputs":
            missing = ", ".join(os.path.basename(p) for p in result["missing"])
            self._append_log("")
            self._append_log(f"Reported output file(s) are missing: {missing}")
            self.status_var.set("Output missing")
            messagebox.showerror(
                "Output missing",
                f"The engine reported writing output that is not on disk:\n{missing}",
                parent=self.root,
            )
        elif kind == "no_output":
            self._append_log("")
            self._append_log("Engine finished but no output file was written.")
            self.status_var.set("Nothing written")
            messagebox.showwarning(
                "Nothing was written",
                "The engine finished but did not write any output file.\n"
                "See the log above for skipped clips or other messages.",
                parent=self.root,
            )
        elif kind == "cancelled":
            self._append_log("")
            self._append_log("Cancelled — the merge did not complete.")
            self.status_var.set("Cancelled")
            names = [os.path.basename(p) for p in result.get("parts", [])]
            if names:
                kept = f"Already finished and kept: {', '.join(names)}"
                self._append_log(kept)
            else:
                kept = "No output was finalized."
            if not self._closing:
                messagebox.showinfo("Cancelled", f"Merge cancelled.\n{kept}", parent=self.root)
        else:
            message = result.get("message", "Unknown error")
            self._append_log("")
            self._append_log(f"ERROR: {message}")
            self.status_var.set("Error")
            messagebox.showerror("Error", message, parent=self.root)


def main():
    root = tk.Tk()
    RushesGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
