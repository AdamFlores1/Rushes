# Rushes

Turn a folder of footage into chronological, size-capped reels. Everything runs
on your machine; nothing is uploaded.

[![CI](https://github.com/AdamFlores1/Rushes/actions/workflows/ci.yml/badge.svg)](https://github.com/AdamFlores1/Rushes/actions/workflows/ci.yml)

![Five sample clips loaded, planned into four parts, and spliced into four downloadable reels](docs/demo.gif)

_Sample clips generated in the browser. The merge section is sped up; in
reality splicing runs at roughly real time._

Rushes is for the unglamorous part of video work: a card full of short clips
that only make sense in order. Drop them in, and it sorts by recording time,
checks each clip for browser decode problems, plans parts that fit your size
cap, and exports them. There is no timeline, no keyframes, no account.

## Two ways to run it

|          | Browser app                                   | Python engine                              |
| -------- | --------------------------------------------- | ------------------------------------------ |
| Install  | `npm install`                                 | Python 3, `ffmpeg`, `moviepy`              |
| Input    | Drag, file picker, folder picker              | Folder path                                |
| Output   | WebM, re-encoded in the tab                   | MP4/MOV/MKV/AVI, stream copy when possible |
| Speed    | Roughly real time                             | Much faster than real time                 |
| Best for | A handful of clips, privacy-sensitive footage | Hundreds of clips, larger files            |

Both paths share the same ideas: probe, sort, plan parts, merge, record what
went into which part.

## Browser app

Requires Node 22 or newer.

```sh
npm install
npm run dev          # http://127.0.0.1:8080
```

```sh
npm run build        # server build in .output/
npm run preview      # serve the build on 127.0.0.1:8081
```

Drop clips on the window, use **Add clips**, **Open folder**, or **Load sample
rushes** for five synthetic clips generated in the browser.

- **Bin** — clips, duration, and where each timestamp came from. The eye icon
  excludes a clip from the merge without deleting it.
- **Reel plan** — how clips group into parts at the current cap, and how full
  each part is.
- **Inspector** — a preview plus frame size, byte size and verification state
  for the selected clip.
- **Room settings** (the sliders icon, [screenshot](docs/screenshots/04-settings.png)) — part
  length, output height, freeze threshold, output name, skip preflight, rebuild
  from scratch.

Merging writes `merged_part1.webm`, `merged_part2.webm`, and so on, plus a
manifest of which clip fingerprints went into which part. Reels and their
manifest persist in IndexedDB per output name, so a reload does not throw away
work; **Clear all** removes both the bin and the saved set.

### What the browser path does under the hood

- **Probing** uses a media element plus a canvas thumbnail. Clips are then
  sorted by embedded creation time, falling back to file modification time, and
  the bin shows which source was used. A WebM with no duration header is probed
  by seeking past the end so the browser scans the clusters, instead of being
  treated as zero-length.
- **Preflight** spot-checks each clip by seeking and drawing frames, looking for
  decode errors or truncation. Static frames are _not_ treated as failure.
- **Splicing** draws every clip into a canvas and records the canvas with
  `MediaRecorder`, at the chosen height with aspect ratio preserved. The encoder
  is drained before the recorder stops so the WebM has a real, seekable
  duration.
- **Rebuild** ignores the manifest and reprocesses every clip from part 1.

### Browser limitations, stated plainly

- Output format is whatever the browser's `MediaRecorder` supports, tried in this order: WebM (VP9/Opus), WebM (VP8/Opus), WebM, then MP4. There is no muxing or encoder choice beyond that list, and the requested file extension cannot force a container the browser cannot record.
- Developed and verified in Chromium. Firefox and Safari are untested. Safari records MP4 rather than WebM, so expect the MP4 fallback there.
- Everything is re-encoded through the canvas, so this is not lossless, and
  merging runs at roughly real time: a 24-minute assembly took about 16.5
  minutes on the machine this was built on.
- Parts can run about 0.2–0.45 s longer than planned because of the encoder
  drain.
- Very large bins are limited by tab memory. Use the Python engine for big jobs.

## Python engine

`engine/video_merger.py` is the same tool for local files, built on FFmpeg and
MoviePy. It is also downloadable from the running browser app.

Rushes pins to a Python version that has prebuilt binary wheels for all of its
dependencies (notably Pillow). Python 3.15+ is unsupported because Pillow ships
no prebuilt Windows wheel for it and cannot be built from source without C
development headers. The launcher below explicitly selects Python 3.13.

### Install dependencies

```sh
pip install moviepy
ffmpeg -version        # ffmpeg and ffprobe must be on PATH
```

### Run via the launcher (recommended)

```powershell
./run-engine.ps1 -d "D:\footage\2024-05-01" -o merged.mp4
./run-engine.ps1 -d . -r --dry-run
./run-engine.ps1 -d . --max-part-seconds 600 --verify
```

Or call `py -3.13` directly:

```sh
py -3.13 engine/video_merger.py -d "D:\footage\2024-05-01" -o merged.mp4
py -3.13 engine/video_merger.py -d . -r --dry-run
py -3.13 engine/video_merger.py -d . --max-part-seconds 600 --verify
```

### GUI (no command line)

`run_gui.py` is a small Tkinter window that wraps the engine so you never have
to type commands. Double-click `launch_gui.bat` (or run `python run_gui.py`
with the project venv), then:

1. **Footage folder** — browse to the folder containing your clips.
2. **Output folder** — browse to the folder where the merged reels should go.
3. (Optional) set output file name, recursive subfolders, deep verify, or max seconds per part.
4. Click **Run**. The engine output streams into the log box.

When **Deep verify** is ticked, the GUI runs the engine's full decode check
first and only starts the merge if every clip is clean. Success is reported only
when the engine actually wrote output part file(s); an empty folder, failed
pre-flight/deep verify, or a run that writes nothing is reported as such instead
of as a successful merge. **Cancel** stops a running job (including child
FFmpeg processes), and closing the window mid-run asks before cancelling.
Progress bars are collapsed into a status percentage so the log stays readable.

The GUI uses `.venv/Scripts/python.exe` (Python 3.13) internally, so it never
falls back to the unsupported system Python 3.15.

### VS Code

The project includes a preconfigured virtual environment (`.venv`, Python 3.13) and
VS Code workspace settings (`.vscode/`) that select it automatically when you open
the folder. This means running `python` in the VS Code integrated terminal — or
launching the debug configuration — uses Python 3.13 by default, never the
unsupported system Python 3.15.

To create the venv yourself if it is missing:

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install moviepy
```

The included launch configuration (`Rushes: Run video_merger.py`) also points at
`.venv/Scripts/python.exe` explicitly.

| Flag                    | Purpose                                                |
| ----------------------- | ------------------------------------------------------ |
| `-d, --directory`       | Folder to read                                         |
| `-o, --output`          | Output file name, e.g. `merged.mp4`                    |
| `-r, --recursive`       | Include subfolders                                     |
| `-n, --dry-run`         | Plan only, merge nothing                               |
| `--max-part-seconds`    | Size cap per part (default 1200)                       |
| `--verify`              | Full-decode verify only (exits without merging)        |
| `--no-preflight`        | Skip the pre-merge check                               |
| `--detect-freezes`      | Report near-static spans (diagnostic only)             |
| `--freeze-min-duration` | Threshold for the above, in seconds                    |
| `--workers`             | Parallel probe workers                                 |
| `--rebuild`             | Ignore `merged.manifest.json` and reprocess everything |

Multi-clip parts try a stream copy first and verify the result against a
frame-exact boundary check. If that check fails, the part is re-encoded at CRF
19 instead of shipping a subtly truncated reel. Single-clip parts keep the
stream copy. Progress and decisions are printed to the console; the manifest
records exactly which source files went into each part so reruns stay
incremental.

The engine keeps its own copy in `public/` so the browser app can offer it as a
download. The two files must stay byte-identical:

```sh
npm run check:engine
```

Edit `engine/video_merger.py`, then copy it over `public/video-merger.py`.

## Checks

```sh
npm run typecheck
npm run lint
npm test
npm run build
```

`npm test` covers part planning, formatting, own-output detection, clip
tracking, and the engine-copy invariant. The Python engine has end-to-end
regression tests that generate tiny clips with FFmpeg:

```sh
pip install moviepy pytest
pytest engine/tests
```

The browser splicing path has no automated media tests and is verified by hand
in a real browser. `docs/REVIEW.md` records which
defects were found and fixed, and which limitations remain.

## Layout

```
src/            browser app (TanStack Start, React, Tailwind)
  lib/video/    probing, planning, inspection, merging, persistence
  lib/store.ts  studio state and merge orchestration
engine/         Python + FFmpeg merge engine
public/         favicon, share card, downloadable engine copy
scripts/        engine-copy check
docs/           review notes and screenshots
```

## Scope

No accounts, no server, no telemetry, no cloud processing. Filename parsing is
generic: timestamps come from embedded metadata or the file's modification time,
not from dashcam- or camera-specific naming schemes. There is no installer and
no signed build; run it from source.

## License

Apache-2.0. See `LICENSE` and `NOTICE`. FFmpeg, ffprobe, Python and MoviePy are
not bundled; install them under their own licenses.
