# Review notes

Defects found while hardening Rushes, what changed, and what is still known to be
limited. Written for whoever picks this up next.

## Fixed problems

- Automatic preflight no longer treats static or unchanged frames as failure. Stillness detection is diagnostic only; a desktop, paused screen, or still mouse looks like a freeze.
- Removed aggressive `ffmpeg -xerror` validation. Recoverable container warnings could abort validation and create false duration gaps.
- Part planning flushes before adding a clip that would pass the configured cap. A single source longer than the cap stays intact in its own part.
- The cap is configurable with `--max-part-seconds` on the Python tool. The default is 1200 seconds.
- Incremental merges reject new footage that belongs before existing parts. Use rebuild for that case.
- Manifest fingerprints include relative path, size, and modification time.
- Browser reels and their manifest now persist in IndexedDB and survive reloads. Storage is keyed by output target, and a saved manifest is discarded if its reel blobs are missing. Clear all removes the saved set.
- The output-name field can be cleared and retyped; it commits on Enter or leaving the field. Switching output targets now applies the new name immediately and loads that target's saved reels instead of silently keeping the old target's state.
- A reload with no clips but saved reels keeps the output rail visible, so restored reels remain downloadable without re-adding footage.
- Browser rebuilds keep old reels until the replacement succeeds and now save the replacement set to IndexedDB; a reload no longer resurrects the pre-rebuild output.
- Browser recordings start without a MediaRecorder timeslice and drain queued frames before stopping. This gives each WebM a real duration header (previously `Infinity`, unseekable in some players) and stops the final clip's tail being truncated.
- Sample generation waits for the recorder to finish before stopping the capture track and drains the last frames, so all five demo clips ingest and no longer come back header-only or several seconds short.
- Sample clips are now encoded two at a time and a blob smaller than 4 KB is retried once. Five simultaneous `MediaRecorder`s were competing for the encoder and the last clip could still arrive header-only, which is how it showed up while recording the demo.
- Python console setup replaces unencodable characters instead of crashing on legacy Windows code pages. Both engine copies are pure ASCII.
- Multi-clip Python stream copies are verified frame-by-frame at every clip boundary. A boundary drop/duplicate is rejected and the part is re-encoded at CRF 19. Single-clip parts keep stream copy.
- Output detection covers the browser choosing WebM even when a different extension was typed.
- MP4 tail metadata parsing no longer assumes a tail slice starts on an atom boundary. Explicit QuickTime creation dates win when present.
- Browser progress accounting no longer double-counts the current clip index.
- Destructive bin and settings actions and drag-and-drop ingestion stop while a job is active.
- Python writes each part and its manifest through staged files. An interrupted commit is completed or rolled back on the next run.
- Python snapshot cleanup happens only after crash recovery, so stale temp files cannot destroy data needed to recover.
- A merged part must have a readable duration close to the planned duration before its manifest entry is committed.
- Rebuild keeps the prior manifest and parts in a recovery folder using same-filesystem renames. Interrupted rebuilds are restored or discarded only when the current output set matches the backup. Conflicts fail closed.

- Python `--rebuild` and the browser rebuild refuse to run when clips recorded in the existing output are not all present, since finishing would delete the only merged copy of them.
- Clearing the bin keeps the manifest and saved reels, so the next splice appends instead of overwriting part 1.
- Browser splicing pauses while the tab is hidden; browsers stop delivering video frames there, which used to bake a frozen picture into the reel.
- A merged source whose size or mtime changed stops the Python run instead of being appended a second time.
- Python output keeps all audio tracks, and re-encodes to even-dimension yuv420p.
- Python `--dry-run` no longer performs crash recovery. Failed preflight, failed `--verify`, and out-of-order appends exit non-zero.
- Browser manifests are keyed by clip fingerprint, so same-named files from different cards are tracked separately.

## Reliability changes

- Python preflight does one full decode pass per pending clip and does not run stillness analysis automatically.
- Full decode validation uses a conservative worker count.
- Python prefers FFmpeg stream copy when clips in a part have matching video and audio stream parameters and stay within the 1080p cap.
- Re-encoded output uses H.264 CRF 19 / medium and AAC 192 kbps. Heights above 1080p are downscaled; lower-res sources are not upscaled.
- Stream-copy checks include codec configuration and extradata. Any copy failure falls back to the high-quality encoder.
- MoviePy source and combined clips close after encode.
- Browser stillness scanning samples long clips more coarsely.
- Browser metadata probes have timeouts and avoid large MP4 metadata windows for non-MP4 containers.
- A clip whose WebM has no duration header is probed by seeking past the end to force the browser to scan the clusters. MediaRecorder-style imports are no longer treated as zero-length and silently skipped.
- Browser merge progress updates within a clip.

## Remaining limitations

- Browser splicing uses HTMLVideoElement, canvas, and MediaRecorder. It runs near real time, re-encodes, and holds output parts in memory until done. A real 24-minute, two-clip merge re-encoded in about 16.5 minutes.
- Python stream copy is attempted for eligible multi-clip parts, but the concat demuxer can drop the next clip's first frame and duplicate the previous clip's last frame at the join. The frame-exact check catches this and falls back to CRF 19, which costs a full re-encode on affected parts.
- Browser recorded parts include a short encoder-drain tail (roughly 0.2-0.45s), so file duration can be slightly longer than the planned part duration shown in the rail.
- Browser verification is a multi-point seek check. Use the bundled Python/FFmpeg tool for full decode.
- MediaRecorder picks the container. A requested extension cannot force an unsupported browser encoder.
- The browser render path captures at 30 fps and is not archival.
- In-browser timestamp parsing is strongest for MP4/MOV. Other containers often fall back to file modification time.
- Python 3.13 is the tested runtime. Python 3.15 has no Windows Pillow wheel at the tested version, so MoviePy cannot be installed there.
- There is no installer and no signed build. Running from source is the supported path.
- No media fixtures are checked in. The Python merge paths are covered by `engine/tests`, which generates clips with FFmpeg; the browser splicing path is verified by hand.
- FFmpeg, ffprobe, Python and MoviePy are not bundled. Nothing here has been audited for redistribution as a packaged application.

## Validation performed

- `npm run typecheck`, `npm run lint`, `npm test`, and `npm run build` pass. Tests: 31 pass, 0 fail (4 engine-copy invariant tests, 27 planning/formatting/tracking tests). `pytest engine/tests`: 12 pass.
- GitHub Actions repeats those four checks on every push to `main` and every pull request (`.github/workflows/ci.yml`).
- `docs/demo.gif` is a real Playwright run of the sample flow (five clips, four parts, four reels), sped up with FFmpeg. `docs/social-preview.png` is the 1280x640 share card.
- Browser end-to-end run (Playwright/Chromium): two 5s clips at a 6s cap produced two parts; the output name cleared and retyped correctly; switching from `first.webm` to `second.webm` and back restored each target's own reels; reload with no clips showed both saved reels and downloaded one; a rebuild to a single 10s part persisted and survived reload; Clear all emptied IndexedDB.
- Downloaded browser reels were probed with FFprobe: VP9/Opus, 1280x720, finite durations (5.25s and 5.45s for 5s planned parts). Before the recorder fix the same output reported `duration=N/A` and `Infinity` in a media element.
- Sample flow produced five clips (24s total) in four parts, with no decode failures.
- Python parsing passed for both engine copies. Their SHA-256 hashes match (`bb12a7c3...`).
- Python smoke checks covered chronology, cap batching, stream-copy eligibility, manifest save/load, staged transaction recovery, rebuild-recovery cases, merged-duration validation, and malformed-file preflight.
- `video_merger.py --help` shows `--max-part-seconds`, `--rebuild`, and `--verify`.
