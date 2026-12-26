import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
import socket
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

# Rushes depends on libraries that ship prebuilt Windows wheels only for a
# bounded range of Python versions. Pillow 11.x has no prebuilt wheel for
# Python 3.15+ and cannot be built from source without C development headers,
# so those interpreters are unsupported. Fail fast with a clear message rather
# than letting a dependency build fail mid-run.
_MIN_PYTHON = (3, 8)
_MAX_PYTHON = (3, 14)
if not (_MIN_PYTHON <= sys.version_info[:2] <= _MAX_PYTHON):
    raise SystemExit(
        f"Unsupported Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}. "
        f"Rushes requires Python {_MIN_PYTHON[0]}.{_MIN_PYTHON[1]} through "
        f"{_MAX_PYTHON[0]}.{_MAX_PYTHON[1]} (Pillow has no prebuilt Windows wheel "
        f"for Python 3.15+). Use a supported interpreter, e.g. `py -3.13`."
    )

from moviepy import VideoFileClip, concatenate_videoclips

DEFAULT_MAX_PART_SECONDS = 1200  # 20 minutes per output part
TARGET_HEIGHT = 1080
REENCODE_CRF = 19
REENCODE_PRESET = "medium"
REENCODE_AUDIO_BITRATE = "192k"
REENCODE_AUDIO_FPS = 48000
VIDEO_EXTENSIONS = ('.mp4', '.mov', '.avi', '.mkv')
SUPPORTED_OUTPUT_EXTENSIONS = ('.mp4', '.mov', '.mkv', '.avi')
STREAM_COPY_OUTPUT_EXTENSIONS = {'.mp4', '.mov', '.mkv'}


def configure_console_streams():
    """
    Keep user-facing output from crashing on legacy console encodings.

    Windows consoles default to a codepage (cp932, cp1252, ...) that cannot
    represent every character a message or a filename may contain. Encoding
    errors then raise UnicodeEncodeError and kill a run that otherwise
    succeeded, so replace unencodable characters instead of raising.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def find_videos(directory, recursive=False):
    """
    Yield full paths of video files in `directory` (unsorted - caller sorts).
    If `recursive` is True, also searches subdirectories.
    """
    if not os.path.isdir(directory):
        raise SystemExit(f"Cannot read directory '{directory}': not a valid directory.")

    if recursive:
        for root, _dirs, files in os.walk(directory):
            for filename in files:
                if filename.lower().endswith(VIDEO_EXTENSIONS):
                    yield os.path.join(root, filename)
        return

    try:
        entries = os.listdir(directory)
    except OSError as e:
        raise SystemExit(f"Cannot read directory '{directory}': {e}")

    for filename in entries:
        full_path = os.path.join(directory, filename)
        if os.path.isfile(full_path) and filename.lower().endswith(VIDEO_EXTENSIONS):
            yield full_path


def _same_path(left, right):
    """Compare filesystem identity where possible, with a canonical-path fallback."""
    try:
        if os.path.exists(left) and os.path.exists(right):
            return os.path.samefile(left, right)
    except OSError:
        pass
    return os.path.normcase(os.path.realpath(os.path.abspath(left))) == os.path.normcase(
        os.path.realpath(os.path.abspath(right))
    )


def is_own_output(path, output, base_name, ext):
    """
    True only when `path` is an output file for *this exact output target*.

    Previous versions compared basenames. That could silently exclude a real
    source clip in another directory merely because it happened to be named
    `merged.mp4` or `merged_part1.mp4`. Exact-path/directory checks avoid that
    false positive while still preventing this script from ingesting its own
    prior output when the output directory is also being scanned.
    """
    actual_output = f"{base_name}{ext}"
    if _same_path(path, actual_output):
        return True

    output_dir = os.path.dirname(os.path.abspath(actual_output)) or os.getcwd()
    path_abs = os.path.abspath(path)
    if os.path.normcase(os.path.dirname(path_abs)) != os.path.normcase(output_dir):
        return False

    name = os.path.basename(path_abs)
    prefix = f"{os.path.basename(base_name)}_part"
    if name.startswith(prefix) and name.endswith(ext):
        middle = name[len(prefix):-len(ext)] if ext else name[len(prefix):]
        if middle.isdigit():
            return True

        # Hard termination during write_videofile/stream-copy can leave the
        # script's own temporary video or MoviePy temporary audio container in
        # the output directory. Do not ever fold those artifacts back into a
        # recursive/source scan on the next run.
        match = re.match(r"^(\d+)(.*)$", middle)
        if match:
            artifact_suffix = match.group(2)
            if artifact_suffix.startswith(".partial") or artifact_suffix.startswith("TEMP_MPY_"):
                return True
    return False


def existing_part_numbers(search_dir, base_name, ext):
    """
    Return {part_number: full_path} for existing '{base_name}_partN{ext}'
    files in `search_dir`. Used after a run completes to find leftover parts
    from a previous, LARGER run - e.g. if this run produced 2 parts but 5
    existed before, part3-5 are now orphaned stale content that would
    otherwise sit alongside the fresh part1-2 unless removed.
    """
    prefix = f"{os.path.basename(base_name)}_part"
    found = {}
    try:
        entries = os.listdir(search_dir)
    except OSError:
        return found
    for name in entries:
        if name.startswith(prefix) and name.endswith(ext):
            middle = name[len(prefix):-len(ext)] if ext else name[len(prefix):]
            if middle.isdigit():
                found[int(middle)] = os.path.join(search_dir, name)
    return found


def manifest_path(base_name):
    """Path to the JSON manifest tracking which clips were merged into which part, for this output target."""
    return f"{base_name}.manifest.json"


class ManifestError(RuntimeError):
    """Raised when merge-tracking state cannot be trusted or persisted."""


def load_manifest(path):
    """
    Load a merge-tracking manifest. A genuinely missing manifest is allowed
    and represents a first run, but an existing unreadable/corrupt manifest is
    *not* silently converted to an empty one: doing so can make valid existing
    output look orphaned and lead to destructive overwrite/cleanup.
    """
    if not os.path.isfile(path):
        return {"parts": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("parts"), dict):
            raise ValueError("unexpected manifest structure")
        return data
    except (OSError, json.JSONDecodeError, ValueError) as e:
        raise ManifestError(f"could not read manifest '{path}': {e}") from e


def validate_manifest_disk_state(manifest, output_dir, base_name, ext):
    """
    Fail closed unless the manifest and numbered part files describe the same
    contiguous output set. Valid JSON alone is not enough to trust destructive
    state: an accidentally emptied/partially-restored manifest beside real
    output files must never authorize overwrite or cleanup.
    """
    parts = manifest.get("parts")
    if not isinstance(parts, dict):
        raise ManifestError("manifest 'parts' must be an object")

    tracked = {}
    seen_clips = set()
    for part_key, entry in parts.items():
        try:
            part_num = int(part_key)
        except (TypeError, ValueError) as e:
            raise ManifestError(f"manifest contains invalid part number {part_key!r}") from e
        if part_num < 1 or str(part_num) != str(part_key):
            raise ManifestError(f"manifest contains invalid part number {part_key!r}")
        if not isinstance(entry, dict):
            raise ManifestError(f"manifest part {part_num} is not an object")
        expected_name = f"{os.path.basename(base_name)}_part{part_num}{ext}"
        if entry.get("filename") != expected_name:
            raise ManifestError(
                f"manifest part {part_num} expects filename {entry.get('filename')!r}; "
                f"expected {expected_name!r} for this output target"
            )
        clips = entry.get("clips", {})
        if not isinstance(clips, dict):
            raise ManifestError(f"manifest part {part_num} has invalid clip tracking data")
        for rel, fingerprint in clips.items():
            if not isinstance(rel, str) or not rel:
                raise ManifestError(f"manifest part {part_num} contains an invalid source path key")
            if rel in seen_clips:
                raise ManifestError(
                    f"manifest tracks source clip {rel!r} in more than one output part"
                )
            seen_clips.add(rel)
            if isinstance(fingerprint, int):
                if fingerprint < 0:
                    raise ManifestError(f"manifest has invalid legacy fingerprint for {rel!r}")
            elif isinstance(fingerprint, dict):
                size = fingerprint.get("size")
                mtime_ns = fingerprint.get("mtime_ns")
                if not isinstance(size, int) or size < 0 or not isinstance(mtime_ns, int) or mtime_ns < 0:
                    raise ManifestError(f"manifest has invalid fingerprint for {rel!r}")
            else:
                raise ManifestError(f"manifest has invalid fingerprint for {rel!r}")
        tracked[part_num] = entry

    if tracked:
        expected_numbers = set(range(1, max(tracked) + 1))
        if set(tracked) != expected_numbers:
            missing_numbers = sorted(expected_numbers - set(tracked))
            raise ManifestError(
                "manifest part sequence is incomplete; missing tracked part number(s): "
                + ", ".join(map(str, missing_numbers))
            )

    existing = existing_part_numbers(output_dir or ".", base_name, ext)
    tracked_numbers = set(tracked)
    existing_numbers = set(existing)

    untracked = sorted(existing_numbers - tracked_numbers)
    if untracked:
        names = ", ".join(os.path.basename(existing[n]) for n in untracked[:5])
        suffix = "..." if len(untracked) > 5 else ""
        raise ManifestError(
            f"existing numbered output is not tracked by the manifest ({names}{suffix}). "
            "Refusing to guess whether it is stale or valuable output. Restore the correct "
            "manifest, move/delete the untracked file manually, choose a different output "
            "target, or use --rebuild only if you intentionally want to regenerate everything."
        )

    missing_files = sorted(tracked_numbers - existing_numbers)
    if missing_files:
        raise ManifestError(
            "manifest references output part file(s) that are missing: "
            + ", ".join(str(n) for n in missing_files)
            + ". Ordinary incremental mode cannot safely reconstruct a hole in the output set; "
              "restore the file(s) or use --rebuild with the full source set."
        )


def load_manifest_for_run(path, output_dir, base_name, ext, rebuild=False):
    """
    Load and cross-check tracking state. `--rebuild` is the only mode allowed
    to intentionally ignore an existing output set.
    """
    if rebuild:
        return {"parts": {}}

    if not os.path.isfile(path):
        existing_parts = existing_part_numbers(output_dir or ".", base_name, ext)
        if existing_parts:
            examples = ", ".join(os.path.basename(p) for _, p in sorted(existing_parts.items())[:3])
            suffix = "..." if len(existing_parts) > 3 else ""
            raise ManifestError(
                f"merge manifest '{path}' is missing, but existing output part(s) were found "
                f"({examples}{suffix}). Refusing to overwrite or delete them without trusted "
                f"tracking state. Restore the manifest, choose a different output name, or use "
                f"--rebuild only if you intentionally want to regenerate the full output set."
            )

    manifest = load_manifest(path)
    validate_manifest_disk_state(manifest, output_dir, base_name, ext)
    return manifest

def save_manifest_to_staging(path, data):
    """Write a complete manifest to a staging file and return its path."""
    tmp_path = f"{path}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        return tmp_path
    except OSError as e:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise ManifestError(f"could not save manifest '{path}': {e}") from e


def save_manifest(path, data):
    """Write the manifest atomically from a fully staged file."""
    tmp_path = save_manifest_to_staging(path, data)
    try:
        os.replace(tmp_path, path)
    except OSError as e:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise ManifestError(f"could not save manifest '{path}': {e}") from e

def _write_json_atomic(path, data):
    """Write JSON to a temp file, fsync it, then replace the destination."""
    tmp_path = f"{path}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    except OSError as e:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise ManifestError(f"could not save '{path}': {e}") from e


def transaction_path(base_name):
    """Journal describing an in-flight part/manifest commit."""
    return f"{base_name}.merge-transaction.json"


def begin_part_commit(base_name, manifest_path, new_manifest, staged_manifest, staged_part, target_part):
    """Record both sides of a part commit before either rename happens."""
    old_manifest_present = os.path.isfile(manifest_path)
    old_manifest = load_manifest(manifest_path) if old_manifest_present else None
    tx = {
        "version": 1,
        "manifest_path": os.path.abspath(manifest_path),
        "target_part": os.path.abspath(target_part),
        "staged_manifest": os.path.abspath(staged_manifest),
        "staged_part": os.path.abspath(staged_part),
        "old_manifest_present": old_manifest_present,
        "old_manifest": old_manifest,
        "new_manifest": new_manifest,
    }
    path = transaction_path(base_name)
    _write_json_atomic(path, tx)
    return path


def _manifest_matches(path, expected):
    if expected is None:
        return not os.path.isfile(path)
    try:
        return load_manifest(path) == expected
    except ManifestError:
        return False


def recover_part_commit(base_name):
    """Finish or roll back a part commit interrupted between two renames."""
    tx_path = transaction_path(base_name)
    if not os.path.isfile(tx_path):
        return False
    try:
        with open(tx_path, "r", encoding="utf-8") as f:
            tx = json.load(f)
        if tx.get("version") != 1:
            raise ValueError("unsupported transaction version")
        m_path = tx["manifest_path"]
        target = tx["target_part"]
        staged_manifest = tx["staged_manifest"]
        staged_part = tx["staged_part"]
        old_manifest = tx["old_manifest"] if tx["old_manifest_present"] else None
        new_manifest = tx["new_manifest"]
        if not isinstance(new_manifest, dict) or (old_manifest is not None and not isinstance(old_manifest, dict)):
            raise ValueError("invalid transaction manifest data")
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
        raise ManifestError(f"could not read merge transaction '{tx_path}': {e}") from e

    current_is_new = _manifest_matches(m_path, new_manifest)
    current_is_old = _manifest_matches(m_path, old_manifest)
    target_exists = os.path.isfile(target)
    staged_manifest_exists = os.path.isfile(staged_manifest)
    staged_part_exists = os.path.isfile(staged_part)
    staged_manifest_is_current = staged_manifest_exists and _manifest_matches(staged_manifest, new_manifest)

    if current_is_new and target_exists:
        action = "complete"
    elif current_is_old and target_exists:
        action = "finish-manifest"
    elif current_is_old and staged_part_exists and staged_manifest_is_current:
        action = "finish-both"
    elif current_is_new and not target_exists and target == staged_part:
        action = "discard-staging"
    elif current_is_new and not target_exists and old_manifest is not None:
        action = "rollback-manifest"
    elif current_is_old and not target_exists and not staged_part_exists:
        action = "discard-staging"
    else:
        raise ManifestError(
            f"merge transaction '{tx_path}' does not match a recoverable on-disk state. "
            "Inspect the manifest, staged files, and numbered parts before continuing."
        )

    if action == "finish-manifest":
        if os.path.isfile(staged_manifest):
            os.replace(staged_manifest, m_path)
        else:
            save_manifest(m_path, new_manifest)
    elif action == "finish-both":
        os.replace(staged_part, target)
        if os.path.isfile(staged_manifest):
            os.replace(staged_manifest, m_path)
        else:
            save_manifest(m_path, new_manifest)
    elif action == "rollback-manifest":
        if tx["old_manifest_present"]:
            save_manifest(m_path, old_manifest)
        elif os.path.exists(m_path):
            os.remove(m_path)

    for path in (staged_manifest, staged_part, tx_path):
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
    return True


def _file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def restore_missing_from_rebuild_backup(backup_dir, base_name):
    """Restore only current output files missing from an otherwise matching set."""
    if not backup_dir or not os.path.isdir(backup_dir):
        return 0
    output_dir = os.path.dirname(base_name) or "."
    restored = 0
    for name in os.listdir(backup_dir):
        if name == "RECOVERY_INFO.json":
            continue
        source = os.path.join(backup_dir, name)
        destination = os.path.join(output_dir, name)
        if os.path.isfile(source) and not os.path.exists(destination):
            os.replace(source, destination)
            restored += 1
    return restored


def rebuild_backup_matches_current(backup_dir, base_name, m_path, ext):
    """Return (same_files, has_missing_current_file) for backup vs current output."""
    if not backup_dir or not os.path.isdir(backup_dir):
        return False, False
    try:
        validate_manifest_disk_state(load_manifest(m_path), os.path.dirname(base_name) or ".", base_name, ext)
    except ManifestError:
        return False, False
    output_dir = os.path.dirname(base_name) or "."
    entries = [name for name in os.listdir(backup_dir) if name != "RECOVERY_INFO.json"]
    if not entries:
        return True, False
    missing_current = False
    for name in entries:
        source = os.path.join(backup_dir, name)
        current = os.path.join(output_dir, name)
        if not os.path.isfile(current):
            missing_current = True
            continue
        if not os.path.isfile(source):
            return False, missing_current
        try:
            if _file_sha256(source) != _file_sha256(current):
                return False, missing_current
        except OSError:
            return False, missing_current
    return True, missing_current


def clip_fingerprint(path, directory):
    """
    Return (relative_path, fingerprint) for manifest coverage checks.

    Fingerprints use size + nanosecond mtime so replacing a source file with a
    different file of the exact same byte size is still detected. Relative
    paths keep manifests portable when the entire source folder moves. Older
    manifests that stored only an integer size remain readable.
    """
    rel = os.path.relpath(path, directory)
    try:
        st = os.stat(path)
        value = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
    except OSError:
        value = None
    return rel, value


def _parse_manifest_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def ensure_rebuild_is_safe(m_path, output_dir, base_name, ext, directory, video_paths):
    """
    A completed rebuild deletes the previous output parts. Only allow that when
    every clip those parts were made from is still among the sources, otherwise
    the merged parts may be the last copy of that footage.
    """
    existing = existing_part_numbers(output_dir or ".", base_name, ext)
    if not existing:
        return

    way_out = (
        "A finished rebuild deletes the existing parts, so nothing was touched. "
        "To keep them, use a different -o name, or move them out of the output folder first."
    )
    try:
        parts = load_manifest(m_path)["parts"]
    except ManifestError as e:
        raise SystemExit(f"Refusing to rebuild: {e}\n{way_out}") from e

    unknown = sorted(
        os.path.basename(path) for number, path in existing.items()
        if not isinstance(parts.get(str(number)), dict) or not parts[str(number)].get("clips")
    )
    if unknown:
        raise SystemExit(
            "Refusing to rebuild: there is no record of which clips went into "
            + ", ".join(unknown) + ".\n" + way_out
        )

    current = dict(clip_fingerprint(p, directory) for p in video_paths)
    lost = set()
    for entry in parts.values():
        clips = entry.get("clips") if isinstance(entry, dict) else None
        if not isinstance(clips, dict):
            raise SystemExit(f"Refusing to rebuild: the manifest has invalid clip data.\n{way_out}")
        for rel, stored in clips.items():
            now = current.get(rel)
            stored_size = stored.get("size") if isinstance(stored, dict) else stored
            # mtime may legitimately differ (copy, sync, touch); a different size may not.
            if now is None or now["size"] != stored_size:
                lost.add(rel)
    if lost:
        listing = "\n".join(f"  - {rel}" for rel in sorted(lost))
        raise SystemExit(
            f"Refusing to rebuild: {len(lost)} clip(s) in the existing output are missing from "
            f"the source folder, or were replaced by a different file:\n{listing}\n{way_out}"
        )


def prune_and_collect(manifest, output_dir):
    """
    Collect source coverage and the latest tracked timestamp from a manifest
    whose disk state has already been validated. Despite the legacy function
    name, this no longer prunes missing entries: losing a tracked output part
    during a run is an unsafe state and must be surfaced, not silently turned
    into permission to renumber or append around the gap.
    """
    covered = {}
    max_valid_part = 0
    latest_end_time = None
    for part_str, entry in manifest.get("parts", {}).items():
        try:
            part_num = int(part_str)
        except (TypeError, ValueError) as e:
            raise ManifestError(f"manifest contains invalid part number {part_str!r}") from e
        filename = entry.get("filename")
        full_path = os.path.join(output_dir or ".", filename)
        if not filename or not os.path.isfile(full_path):
            raise ManifestError(
                f"tracked output part {part_num} disappeared during the run: {filename!r}. "
                "Refusing to continue incremental processing."
            )
        clips = entry.get("clips", {})
        if not isinstance(clips, dict):
            raise ManifestError(f"manifest part {part_num} has invalid clip tracking data")
        covered.update(clips)
        max_valid_part = max(max_valid_part, part_num)
        end_time = _parse_manifest_time(entry.get("end_time"))
        if end_time is not None and (latest_end_time is None or end_time > latest_end_time):
            latest_end_time = end_time
    return covered, max_valid_part, latest_end_time

def probe_metadata(path):
    """
    Single ffprobe call returning (creation_time, duration) for one file:
    creation_time as a timezone-aware datetime (or None if absent/unparsable),
    duration as a float in seconds (or None if unavailable). Combined into one
    call rather than two separate ones - halves the number of subprocess
    spawns, which matters once this runs concurrently across a whole library,
    since process-startup overhead dominates for a metadata-only read this
    small. Requires ffprobe on PATH (bundled with ffmpeg, which moviepy
    already depends on).
    """
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "quiet",
                "-print_format", "json",
                "-show_entries",
                "format=duration:format_tags=creation_time:stream=codec_type,duration:stream_tags=creation_time",
                path,
            ],
            capture_output=True, text=True, timeout=30,
        )
        data = json.loads(result.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError, FileNotFoundError, OSError):
        return None, None

    tag = data.get("format", {}).get("tags", {}).get("creation_time")
    if not tag:
        for stream in data.get("streams", []):
            tag = stream.get("tags", {}).get("creation_time")
            if tag:
                break

    creation_time = None
    if tag:
        try:
            creation_time = datetime.strptime(tag, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        except ValueError:
            try:
                creation_time = datetime.fromisoformat(tag.replace("Z", "+00:00"))
                if creation_time.tzinfo is None:
                    creation_time = creation_time.replace(tzinfo=timezone.utc)
            except ValueError:
                creation_time = None

    duration = None
    duration_candidates = [data.get("format", {}).get("duration")]
    video_stream = next(
        (stream for stream in data.get("streams", []) if stream.get("codec_type") == "video"),
        None,
    )
    if video_stream is not None:
        duration_candidates.append(video_stream.get("duration"))
    for duration_str in duration_candidates:
        if duration_str is None:
            continue
        try:
            candidate = float(duration_str)
        except (TypeError, ValueError):
            continue
        if candidate > 0:
            duration = candidate
            break

    return creation_time, duration


def scan_videos(video_paths, workers=None):
    """
    Probe every clip's embedded timestamp and duration concurrently, then
    return (sorted_paths, stats, durations, timestamps).

    ffprobe calls are subprocess/I/O-bound, not CPU-bound, so a thread pool is
    used rather than multiprocessing - there's no GIL contention to work
    around, and threads avoid stacking extra process-startup overhead on top
    of the ffprobe subprocesses themselves. `workers=None` lets
    ThreadPoolExecutor pick its own default (min(32, cpu_count + 4)).

    All results are collected before anything is printed, so warning messages
    stay in a stable, deterministic order (matching `video_paths` order)
    regardless of which probe happens to finish first - printing during
    concurrent execution would interleave unpredictably between runs.

    Sort key and mtime-fallback logic matches the previous sequential
    implementation: filename is a tiebreaker (segmented recordings from
    GoPro/dashcams/drones often share one creation_time across all segments,
    so timestamp alone can't order them), and a clip with no embedded
    timestamp falls back to file-modified time with a warning.
    """
    results = {}
    if workers is not None:
        workers = max(1, workers)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_path = {executor.submit(probe_metadata, p): p for p in video_paths}
        for future in as_completed(future_to_path):
            path = future_to_path[future]
            try:
                results[path] = future.result()
            except Exception:
                results[path] = (None, None)

    stats = {'metadata': 0, 'fallback': 0}
    durations = {}
    timestamps = {}
    sort_keys = {}
    for path in video_paths:
        creation_time, duration = results[path]
        durations[path] = duration
        if creation_time is None:
            stats['fallback'] += 1
            print(f"  Warning: no embedded timestamp for '{os.path.basename(path)}', "
                  f"using file-modified time instead.")
            creation_time = datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc)
        else:
            stats['metadata'] += 1
        timestamps[path] = creation_time
        sort_keys[path] = (creation_time, os.path.basename(path), os.path.normcase(os.path.abspath(path)))

    sorted_paths = sorted(video_paths, key=lambda p: sort_keys[p])
    return sorted_paths, stats, durations, timestamps


# FFmpeg's throwaway null output complains when two decoded frames round to the
# same output timestamp. Every frame still decoded, so it is not a source fault.
_NULL_MUXER_DTS_RE = re.compile(
    r"^\[null @ [^\]]+\] Application provided invalid, non monotonically increasing dts to muxer"
)


def _decode_error_lines(stderr):
    """Return the stderr lines from a null-output decode that indicate a real problem."""
    errors = []
    ignoring = False
    for line in stderr.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("frame="):
            continue
        if _NULL_MUXER_DTS_RE.match(stripped):
            ignoring = True
            continue
        if ignoring and stripped.startswith("Last message repeated"):
            continue
        ignoring = False
        errors.append(stripped)
    return errors


def verify_clip(path):
    """
    Fully decode `path`'s video stream via ffmpeg (no output file written, no
    re-encoding) to check whether the file is readable end-to-end AND whether
    its actual decodable content matches its declared duration. Returns None
    if clean, or a short problem description otherwise.

    Two distinct, complementary signals are checked - verified empirically
    that relying on only one of them misses real problems:

      1. Genuine decode errors on stderr (byte-level corruption, e.g. a
         truncated recording missing data partway through).
      2. A GAP between the container's declared duration and how far ffmpeg
         actually got, even with ZERO decode errors. Confirmed by direct
         testing that this can happen independently of (1): a file can
         decode start-to-finish without a single error while its header
         still overstates the real content (e.g. a recorder like OBS killed
         before properly finalizing the file's duration metadata). moviepy
         trusts the declared duration and silently repeats the last real
         frame for the gap - that gap, not the presence of "errors" per se,
         is what actually produces a sustained freeze in a merged output.

    ffmpeg's exit code is NOT a reliable signal for (1) - verified
    empirically it stays 0 even after real mid-stream decode errors (it just
    skips past bad packets and keeps going).
    """
    video_declared = 0.0
    container_declared = 0.0
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_entries", "format=duration:stream=codec_type,duration", path],
            capture_output=True, text=True, timeout=30,
        )
        probe_data = json.loads(probe.stdout)
        video_stream = next(
            (st for st in probe_data.get("streams", []) if st.get("codec_type") == "video"),
            {},
        )
        video_declared = float(video_stream.get("duration") or 0)
        container_declared = float(probe_data.get("format", {}).get("duration") or 0)
        declared = video_declared or container_declared
    except (subprocess.SubprocessError, json.JSONDecodeError, ValueError, OSError):
        declared = 0

    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-stats", "-i", path, "-map", "0:v:0", "-f", "null", "-"],
            capture_output=True, text=True, timeout=600,
        )
    except subprocess.SubprocessError as e:
        return f"could not run ffmpeg ({e})"

    # -stats writes its own progress line(s) to stderr even on a clean file
    # (separated by \r, which splitlines() also recognizes) - those aren't
    # errors, so exclude them before treating anything left as a real problem.
    error_lines = _decode_error_lines(result.stderr)
    if error_lines:
        return error_lines[0]

    if declared > 0:
        matches = re.findall(r"time=(\d+):(\d\d):(\d\d\.\d+)", result.stderr)
        if matches:
            h, m, s = matches[-1]  # last match = final/most-complete progress update
            actual = int(h) * 3600 + int(m) * 60 + float(s)
            gap = declared - actual
            if gap > max(1.0, declared * 0.02):  # >1s or >2% of declared, whichever is larger
                return (f"declared video duration {declared:.1f}s but only {actual:.1f}s of video "
                         f"actually decoded (gap: {gap:.1f}s) - likely an improperly finalized "
                         f"recording")

    av_gap = container_declared - video_declared
    if video_declared > 0 and av_gap > max(1.0, video_declared * 0.02):
        return (f"container duration {container_declared:.1f}s exceeds the video stream by "
                f"{av_gap:.1f}s; MoviePy may repeat the final video frame while longer audio continues")

    return None


def effective_decode_workers(workers):
    """Keep full-video ffmpeg scans from spawning dozens of decoders at once."""
    if workers is not None:
        return max(1, workers)
    cpu = os.cpu_count() or 4
    return max(1, min(4, cpu // 2))


def verify_library(video_paths, workers=None):
    """
    Fully decode every clip concurrently and report which ones have a decode
    problem, without merging or writing anything. Meant to be run BEFORE a
    merge, so a truncated/corrupted source clip gets caught and can be fixed
    or removed up front, instead of being discovered later as a frozen
    segment buried inside an already-finished multi-part output.
    """
    print(f"Verifying {len(video_paths)} clip(s) - this fully decodes each file, "
          f"so it can take a while on a large or long library...")
    problems = {}
    with ThreadPoolExecutor(max_workers=effective_decode_workers(workers)) as executor:
        future_to_path = {executor.submit(verify_clip, p): p for p in video_paths}
        for future in as_completed(future_to_path):
            path = future_to_path[future]
            try:
                issue = future.result()
            except Exception as e:
                issue = f"verification error ({e})"
            if issue:
                problems[path] = issue

    if not problems:
        print(f"\nAll {len(video_paths)} clip(s) decoded cleanly - no truncation/corruption detected.")
        return True

    print(f"\n{len(problems)} of {len(video_paths)} clip(s) have a decode problem - merging "
          f"these as-is would silently freeze on the last good frame for the rest of the clip:\n")
    for path in sorted(problems):
        print(f"  - {os.path.basename(path)}: {problems[path]}")
    return False


def detect_freezes(path, min_duration=5.0, noise_db=-60):
    """
    Detect stretches of near-static video CONTENT within a clip, using
    ffmpeg's own freezedetect filter (built for exactly this - comparing
    consecutive frames for near-zero difference - rather than hand-rolled
    frame sampling). This is a different failure mode than verify_clip:
    the file can be 100% structurally valid, correct duration and all, and
    still contain a long run of unchanging frames - e.g. a recording of a
    hung/unresponsive application, which Windows keeps compositing as its
    last-rendered frame for as long as the hang lasts.

    Returns a list of (start_seconds, duration_seconds) tuples, one per
    detected freeze of at least `min_duration` seconds. If a freeze is still
    ongoing at end-of-file, ffmpeg logs a freeze_start with no matching
    freeze_duration/freeze_end - verified empirically this happens when a
    clip is cut while still frozen (e.g. recording stopped mid-hang) - that
    case is handled by computing duration against the clip's total length.
    """
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_entries", "format=duration:stream=codec_type,duration", path],
            capture_output=True, text=True, timeout=30,
        )
        probe_data = json.loads(probe.stdout)
        video_stream = next(
            (st for st in probe_data.get("streams", []) if st.get("codec_type") == "video"),
            {},
        )
        total_duration = float(
            video_stream.get("duration")
            or probe_data.get("format", {}).get("duration")
            or 0
        )
    except (subprocess.SubprocessError, json.JSONDecodeError, ValueError, OSError):
        total_duration = 0

    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "info", "-i", path,
             "-vf", f"freezedetect=n={noise_db}dB:d={min_duration}",
             "-map", "0:v:0", "-f", "null", "-"],
            capture_output=True, text=True, timeout=600,
        )
    except subprocess.SubprocessError:
        return []

    stderr = result.stderr
    starts = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", stderr)]
    durations = [float(x) for x in re.findall(r"freeze_duration:\s*([\d.]+)", stderr)]

    freezes = []
    for i, start in enumerate(starts):
        if i < len(durations):
            freezes.append((start, durations[i]))
        elif total_duration > start:
            freezes.append((start, total_duration - start))
    return freezes


def scan_for_freezes(video_paths, min_duration=5.0, noise_db=-60, workers=None):
    """
    Detect long near-static stretches across all clips concurrently and
    report them as a diagnostic only. This does NOT prove the recording froze:
    normal inactivity, a paused screen, or not moving the mouse can trigger it.
    """
    print(f"Scanning {len(video_paths)} clip(s) for near-static stretches of "
          f"{min_duration:.0f}s or longer - this fully decodes each file, so it "
          f"can take a while on a large or long library...")
    results = {}
    with ThreadPoolExecutor(max_workers=effective_decode_workers(workers)) as executor:
        future_to_path = {
            executor.submit(detect_freezes, p, min_duration, noise_db): p
            for p in video_paths
        }
        for future in as_completed(future_to_path):
            path = future_to_path[future]
            try:
                freezes = future.result()
            except Exception as e:
                freezes = []
                print(f"  Warning: could not scan '{os.path.basename(path)}' ({e})")
            if freezes:
                results[path] = freezes

    if not results:
        print(f"\nNo near-static stretches of {min_duration:.0f}s or longer found in "
              f"{len(video_paths)} clip(s).")
        return

    total_frozen = sum(d for freezes in results.values() for _, d in freezes)
    print(f"\n{len(results)} of {len(video_paths)} clip(s) contain a near-static stretch of "
          f"{min_duration:.0f}s or longer (~{total_frozen / 60:.1f} total minutes):\n")
    for path in sorted(results):
        print(f"  {os.path.basename(path)}:")
        for start, duration in results[path]:
            mins_s, secs_s = divmod(int(start), 60)
            print(f"    - picture nearly unchanged for {duration:.0f}s starting at {mins_s}m{secs_s:02d}s")


def preflight_scan_clip(path):
    """
    Fully decode one clip once and return hard problems that should block a
    merge. Static/unchanged-picture detection is intentionally NOT part of the
    automatic pre-flight check: an unchanged desktop, paused game, still image,
    or simply not moving the mouse can look identical to a genuine application
    freeze. Use --detect-freezes only as an optional diagnostic if wanted.

    This uses ffmpeg at error log level rather than -xerror. -xerror is too
    aggressive for validation because recoverable container warnings (for
    example QuickTime/MP4 metadata parsing fallbacks) can make it abort early
    even when the video itself is decodable.
    """
    problems = []

    video_declared = 0.0
    container_declared = 0.0
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_entries", "format=duration:stream=codec_type,duration", path],
            capture_output=True, text=True, timeout=30,
        )
        probe_data = json.loads(probe.stdout)
        video_stream = next(
            (st for st in probe_data.get("streams", []) if st.get("codec_type") == "video"),
            {},
        )
        audio_stream = next(
            (st for st in probe_data.get("streams", []) if st.get("codec_type") == "audio"),
            None,
        )
        video_declared = float(video_stream.get("duration") or 0)
        container_declared = float(probe_data.get("format", {}).get("duration") or 0)
        declared = video_declared or container_declared
    except (subprocess.SubprocessError, json.JSONDecodeError, ValueError, OSError):
        declared = 0.0
        audio_stream = None

    if declared <= 0:
        problems.append("no readable positive video/container duration was reported by ffprobe")

    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-v", "error", "-stats",
             "-i", path, "-map", "0:v:0", "-an", "-f", "null", "-"],
            capture_output=True, text=True, timeout=600,
        )
    except (subprocess.SubprocessError, FileNotFoundError, OSError) as e:
        return [f"could not run ffmpeg ({e})"]

    stderr = result.stderr

    # -stats emits progress lines on stderr even when -v error is selected.
    # Everything else that survives error-level filtering is a genuine ffmpeg
    # error worth surfacing. Recoverable warning-level metadata messages are not
    # treated as corruption.
    error_lines = _decode_error_lines(stderr)
    if error_lines:
        # Keep the first few distinct errors without flooding the console.
        seen = set()
        for line in error_lines:
            if line not in seen:
                problems.append(f"decode error: {line}")
                seen.add(line)
            if len(seen) >= 3:
                break
    if result.returncode != 0 and not error_lines:
        problems.append(f"ffmpeg video decode exited with status {result.returncode}")

    # Validate the primary audio stream too. The previous preflight decoded
    # video only, so an audio-corrupt recording could pass validation and fail
    # or degrade later during concat/re-encode.
    if audio_stream is not None:
        try:
            audio_result = subprocess.run(
                ["ffmpeg", "-hide_banner", "-v", "error", "-i", path,
                 "-map", "0:a", "-vn", "-f", "null", "-"],
                capture_output=True, text=True, timeout=600,
            )
            audio_errors = _decode_error_lines(audio_result.stderr)
            if audio_errors:
                for line in audio_errors[:3]:
                    problems.append(f"audio decode error: {line}")
            elif audio_result.returncode != 0:
                problems.append(f"ffmpeg audio decode exited with status {audio_result.returncode}")
        except (subprocess.SubprocessError, FileNotFoundError, OSError) as e:
            problems.append(f"could not validate audio stream ({e})")

    matches = re.findall(r"time=(\d+):(\d\d):(\d\d\.\d+)", stderr)
    actual = None
    if matches:
        h, m, sec = matches[-1]
        actual = int(h) * 3600 + int(m) * 60 + float(sec)

    if declared > 0 and actual is not None:
        gap = declared - actual
        if gap > max(1.0, declared * 0.02):
            problems.append(
                f"declared video duration {declared:.1f}s but only {actual:.1f}s "
                f"actually decoded (gap: {gap:.1f}s)"
            )

    av_gap = container_declared - video_declared
    if video_declared > 0 and av_gap > max(1.0, video_declared * 0.02):
        problems.append(
            f"container duration {container_declared:.1f}s exceeds the video stream by "
            f"{av_gap:.1f}s; MoviePy may repeat the final video frame while longer audio continues"
        )

    return problems


def preflight_check(video_paths, workers=None):
    """
    Fully decode every pending clip once and block only on structural/decode or
    duration problems. Static-picture spans are deliberately ignored here
    because they cannot reliably distinguish a hung application from ordinary
    inactivity in screen recordings.
    """
    print(f"Pre-flight check: verifying {len(video_paths)} new clip(s) for "
          f"corruption/truncation before merging...")
    problems = {}
    with ThreadPoolExecutor(max_workers=effective_decode_workers(workers)) as executor:
        future_to_path = {
            executor.submit(preflight_scan_clip, p): p
            for p in video_paths
        }
        for future in as_completed(future_to_path):
            path = future_to_path[future]
            try:
                issues = future.result()
            except Exception as e:
                issues = [f"pre-flight check error ({e})"]
            if issues:
                problems[path] = issues

    if not problems:
        print("Pre-flight check passed - no blocking decode/truncation problems found.")
        return True

    print(f"\nPre-flight check FAILED - {len(problems)} of {len(video_paths)} clip(s) have a "
          f"blocking problem. Stopping before merging or writing anything:\n")
    for path in sorted(problems):
        print(f"  {os.path.basename(path)}:")
        for issue in problems[path]:
            print(f"    - {issue}")
    print("\nFix or remove the affected clip(s) above, then re-run. Nothing was written.")
    return False


def probe_stream_profile(path):
    """
    Return the primary video stream and every audio stream's properties needed to decide whether
    a part can be concatenated with FFmpeg stream copy (no re-encode, therefore
    no quality loss). A conservative exact-match test is intentional: false
    negatives merely fall back to the high-quality encoder; false positives
    could produce a malformed concat.
    """
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-print_format", "json", "-show_data",
                "-show_entries",
                "stream=codec_type,codec_name,codec_tag_string,profile,level,width,height,"
                "sample_aspect_ratio,display_aspect_ratio,pix_fmt,color_range,color_space,"
                "color_transfer,color_primaries,chroma_location,field_order,r_frame_rate,"
                "avg_frame_rate,time_base,sample_fmt,sample_rate,channels,channel_layout,extradata:"
                "stream_tags=rotate:stream_side_data=rotation",
                path,
            ],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return None
        data = json.loads(result.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        return None

    streams = data.get("streams", [])
    video = next((st for st in streams if st.get("codec_type") == "video"), None)
    audio = [st for st in streams if st.get("codec_type") == "audio"]
    if video is None:
        return None

    video_keys = (
        "codec_name", "codec_tag_string", "profile", "level", "width", "height",
        "sample_aspect_ratio", "display_aspect_ratio", "pix_fmt", "color_range",
        "color_space", "color_transfer", "color_primaries", "chroma_location",
        "field_order", "r_frame_rate", "avg_frame_rate", "time_base", "extradata",
    )
    audio_keys = (
        "codec_name", "codec_tag_string", "profile", "sample_fmt", "sample_rate",
        "channels", "channel_layout", "time_base", "extradata",
    )
    rotation = video.get("tags", {}).get("rotate")
    for side_data in video.get("side_data_list", []) or []:
        if side_data.get("rotation") is not None:
            rotation = side_data.get("rotation")
            break

    video_profile = {key: video.get(key) for key in video_keys}
    video_profile["rotation"] = rotation
    return {
        "video": video_profile,
        "audio": [{key: st.get(key) for key in audio_keys} for st in audio],
    }


def can_stream_copy(profiles, output_ext):
    """True only when every clip can be joined without decoding/re-encoding."""
    if output_ext.lower() not in STREAM_COPY_OUTPUT_EXTENSIONS or not profiles:
        return False
    if any(profile is None for profile in profiles):
        return False

    # The quality policy caps output at 1080p. Any taller source therefore
    # needs a real encode so it can be downscaled instead of copied unchanged.
    for profile in profiles:
        try:
            if int(profile["video"].get("height") or 0) > TARGET_HEIGHT:
                return False
        except (TypeError, ValueError):
            return False

    first = profiles[0]
    return all(profile == first for profile in profiles[1:])


def _ffconcat_escape(path):
    """Escape an absolute path for FFmpeg's concat-demuxer file syntax."""
    normalized = os.path.abspath(path).replace("\\", "/")
    return normalized.replace("'", "'\\''")


def _ffprobe_frame_count(path):
    """Return the number of video packets in `path`. Fast; no decode."""
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path],
        text=True,
    ).strip()
    return int(out) if out else 0


def _ffprobe_duration(path):
    """Return the duration in seconds of `path`. Fast; no decode."""
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        text=True,
    ).strip()
    return float(out) if out else 0.0


def _frame_md5_at(path, timestamp):
    """Return the MD5 of the single video frame at `timestamp` seconds."""
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(timestamp), "-i", path,
         "-map", "0:v:0", "-frames:v", "1", "-f", "framemd5", "-"],
        capture_output=True, text=True,
    ).stdout
    for line in out.splitlines():
        if line and not line.startswith("#"):
            return line.rsplit(",", 1)[-1].strip()
    return None


def _stream_copy_frame_exact(batch_paths, output_path):
    """
    Verify a stream-copy concat lost no frames: the output stores as many as the
    inputs, and the frames on both sides of each join are there. Timestamps may
    overlap by about a frame at a join, which a player can skip.

    The FFmpeg concat demuxer with -c copy does not modify packets, so when
    the last frame of one clip and the first frame of the next share a
    demuxer-shifted timestamp (common when a clip ends in a frozen frame),
    one frame can be dropped or duplicated at the boundary. Frame count alone
    is not sufficient proof, so we also spot-check each clip boundary.
    """
    expected_total = 0
    clip_first_md5 = []
    clip_last_md5 = []
    clip_durations = []

    for path in batch_paths:
        count = _ffprobe_frame_count(path)
        expected_total += count
        duration = _ffprobe_duration(path)
        clip_durations.append(duration)
        first = _frame_md5_at(path, 0.0)
        last = _frame_md5_at(path, max(0.0, duration - 0.1))
        clip_first_md5.append(first)
        clip_last_md5.append(last)

    output_total = _ffprobe_frame_count(output_path)
    if output_total != expected_total:
        return False

    # Single-clip parts have no join; frame count match is sufficient.
    if len(batch_paths) == 1:
        return True

    # Spot-check each boundary: last frame of clip i and first frame of
    # clip i+1 must both appear in the output around the expected boundary.
    cumulative = 0.0
    for i in range(len(batch_paths) - 1):
        cumulative += clip_durations[i]
        window = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", str(max(0.0, cumulative - 0.2)),
             "-t", "0.5", "-i", output_path, "-map", "0:v:0",
             # Keep frames whose timestamps overlap at the join. Without this FFmpeg
             # drops one while decoding and it looks missing from the file.
             "-fps_mode", "passthrough", "-f", "framemd5", "-"],
            capture_output=True, text=True,
        ).stdout
        boundary_hashes = {
            line.rsplit(",", 1)[-1].strip()
            for line in window.splitlines()
            if line and not line.startswith("#")
        }
        if clip_last_md5[i] and clip_last_md5[i] not in boundary_hashes:
            return False
        if clip_first_md5[i + 1] and clip_first_md5[i + 1] not in boundary_hashes:
            return False

    return True


def try_stream_copy(batch_paths, temp_filename, profiles):
    """
    Attempt a lossless FFmpeg concat-demuxer copy. Returns True on success.
    Any failure is non-fatal: the caller removes the partial file and falls
    back to the CRF-19 re-encode path.

    Multi-clip parts are verified for frame-exactness after encoding; if the
    concat demuxer dropped or duplicated a frame at a clip boundary, the
    output is rejected and the caller falls back to re-encoding.
    """
    output_ext = os.path.splitext(temp_filename)[1].lower()
    if not can_stream_copy(profiles, output_ext):
        return False

    concat_path = None
    try:
        output_dir = os.path.dirname(temp_filename) or "."
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".ffconcat", prefix=f"{os.path.basename(temp_filename)}.",
            dir=output_dir, delete=False, encoding="utf-8", newline="\n",
        ) as concat_file:
            concat_path = concat_file.name
            concat_file.write("ffconcat version 1.0\n")
            for path in batch_paths:
                concat_file.write(f"file '{_ffconcat_escape(path)}'\n")

        command = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", concat_path,
            "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
        ]
        if output_ext in {".mp4", ".mov"}:
            command += ["-movflags", "+faststart"]
        command.append(temp_filename)

        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode == 0 and os.path.isfile(temp_filename) and os.path.getsize(temp_filename) > 0:
            if len(batch_paths) > 1 and not _stream_copy_frame_exact(batch_paths, temp_filename):
                try:
                    os.remove(temp_filename)
                except OSError:
                    pass
                print(
                    f"  Stream-copy output was not frame-exact at a clip boundary; "
                    f"falling back to CRF {REENCODE_CRF}."
                )
                return False
            return True

        detail = next((line.strip() for line in result.stderr.splitlines() if line.strip()), "unknown FFmpeg error")
        print(f"  Lossless stream-copy was not usable ({detail}); falling back to CRF {REENCODE_CRF}.")
        return False
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  Lossless stream-copy could not be attempted ({e}); falling back to CRF {REENCODE_CRF}.")
        return False
    finally:
        if concat_path:
            try:
                os.remove(concat_path)
            except OSError:
                pass


def open_clip_for_encode(path, profile):
    """
    Open a source for re-encoding without ever upscaling it. Sources above the
    1080p height cap are downscaled during FFmpeg decoding; 1080p and smaller
    sources are opened at their native resolution.
    """
    height = None
    if profile is not None:
        try:
            height = int(profile["video"].get("height") or 0)
        except (TypeError, ValueError, KeyError):
            height = None

    if height is not None and height > TARGET_HEIGHT:
        return VideoFileClip(path, target_resolution=(None, TARGET_HEIGHT))
    return VideoFileClip(path)


def _audio_track_count(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=index", "-of", "csv=p=0", path],
        text=True,
    )
    return len(out.split())


def replace_with_all_audio_tracks(batch_paths, track_counts, durations, video_file):
    """
    MoviePy only writes one audio track. When any source has more (OBS keeps the
    mic on its own track), rebuild every track with FFmpeg and mux them next to
    the already encoded video. A clip without track N contributes silence to it.
    """
    root, ext = os.path.splitext(video_file)
    muxed = f"{root}.audio{ext}"
    work = tempfile.mkdtemp(
        prefix=f"{os.path.basename(video_file)}.", dir=os.path.dirname(os.path.abspath(video_file))
    )
    ffmpeg = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    pcm = ["-ac", "2", "-ar", str(REENCODE_AUDIO_FPS), "-c:a", "pcm_s16le"]
    try:
        tracks = []
        for track in range(max(track_counts)):
            listing = os.path.join(work, f"track{track}.ffconcat")
            with open(listing, "w", encoding="utf-8", newline="\n") as f:
                f.write("ffconcat version 1.0\n")
                for i, (path, count, duration) in enumerate(zip(batch_paths, track_counts, durations)):
                    piece = os.path.join(work, f"track{track}_clip{i}.wav")
                    if track < count:
                        source = ["-i", path, "-map", f"0:a:{track}", "-af", "apad"]
                    else:
                        source = ["-f", "lavfi", "-i", f"anullsrc=r={REENCODE_AUDIO_FPS}:cl=stereo"]
                    subprocess.run(ffmpeg + source + pcm + ["-t", f"{duration:.6f}", piece], check=True)
                    f.write(f"file '{_ffconcat_escape(piece)}'\n")
            joined = os.path.join(work, f"track{track}.wav")
            subprocess.run(
                ffmpeg + ["-f", "concat", "-safe", "0", "-i", listing, "-c", "copy", joined], check=True
            )
            tracks.append(joined)

        command = ffmpeg + ["-i", video_file]
        for joined in tracks:
            command += ["-i", joined]
        command += ["-map", "0:v:0"]
        for index in range(len(tracks)):
            command += ["-map", f"{index + 1}:a:0"]
        command += ["-c:v", "copy", "-c:a", "aac", "-b:a", REENCODE_AUDIO_BITRATE]
        if ext.lower() in {".mp4", ".mov"}:
            command += ["-movflags", "+faststart"]
        subprocess.run(command + [muxed], check=True)
        os.replace(muxed, video_file)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if os.path.exists(muxed):
            os.remove(muxed)


def write_part_to_staging(batch_paths, filename):
    """Write one part to a temporary file and return (mode, temp_filename)."""
    print(f"Writing {filename} ({len(batch_paths)} clips):")
    for p in batch_paths:
        print(f"  - {os.path.basename(p)}")

    root, ext = os.path.splitext(filename)
    temp_filename = f"{root}.partial{ext}"
    profiles = [probe_stream_profile(path) for path in batch_paths]
    clips = []
    combined = None

    try:
        if try_stream_copy(batch_paths, temp_filename, profiles):
            print("  Quality mode: lossless stream copy (no video/audio re-encoding).")
            return "stream-copy", temp_filename

        try:
            if os.path.exists(temp_filename):
                os.remove(temp_filename)
        except OSError:
            pass

        for path, profile in zip(batch_paths, profiles):
            clips.append(open_clip_for_encode(path, profile))

        method = "chain" if len({tuple(c.size) for c in clips}) == 1 else "compose"
        combined = concatenate_videoclips(clips, method=method)

        # H.264 4:2:0 needs even dimensions. Without this, a 2.7K source scales to
        # 1921x1080 and comes out as High 4:4:4, which many players can't decode.
        ffmpeg_params = [
            "-crf", str(REENCODE_CRF),
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-pix_fmt", "yuv420p",
        ]
        if ext.lower() in {".mp4", ".mov"}:
            ffmpeg_params += ["-movflags", "+faststart"]

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            combined.write_videofile(
                temp_filename,
                codec="libx264",
                preset=REENCODE_PRESET,
                audio_codec="aac",
                audio_bitrate=REENCODE_AUDIO_BITRATE,
                audio_fps=REENCODE_AUDIO_FPS,
                ffmpeg_params=ffmpeg_params,
                # MoviePy defaults to the working directory for its temporary audio.
                temp_audiofile_path=os.path.dirname(os.path.abspath(temp_filename)),
            )

        track_counts = [_audio_track_count(path) for path in batch_paths]
        if max(track_counts) > 1:
            replace_with_all_audio_tracks(
                batch_paths, track_counts, [c.duration for c in clips], temp_filename
            )

        if caught:
            frame_warnings = [w for w in caught if issubclass(w.category, UserWarning)]
            if frame_warnings:
                print(f"  Note: {len(frame_warnings)} warning(s) during this write - likely a "
                      f"corrupted or incomplete source clip among: "
                      f"{', '.join(os.path.basename(p) for p in batch_paths)}. "
                      f"Check {filename} for frozen/glitched frames.")

        print(
            f"  Quality mode: H.264 CRF {REENCODE_CRF} ({REENCODE_PRESET}), "
            f"AAC {REENCODE_AUDIO_BITRATE}; max height {TARGET_HEIGHT}p, no upscaling."
        )
        return "re-encode", temp_filename
    except Exception:
        try:
            if os.path.exists(temp_filename):
                os.remove(temp_filename)
        except OSError:
            pass
        raise
    finally:
        if combined is not None:
            try:
                combined.close()
            except Exception:
                pass
        for clip in clips:
            try:
                clip.close()
            except Exception:
                pass


def write_part(batch_paths, filename):
    """Compatibility wrapper used by external callers and smoke checks."""
    mode, temp_filename = write_part_to_staging(batch_paths, filename)
    os.replace(temp_filename, filename)
    return mode

def preview_batches(video_paths, durations, base_name, ext, output_dir, start_part_number=1, max_part_seconds=DEFAULT_MAX_PART_SECONDS):
    """
    Simulate the batching loop using ffprobe-derived durations (fast, no
    frame decoding) and print the planned parts without writing or encoding
    anything. Mirrors the real loop's accumulate-then-cut-at-the-configured-cap
    logic, so the preview should closely match what a real run would produce
    - "closely" rather than "exactly", since ffprobe's container-level
    duration can occasionally differ very slightly from what moviepy decodes
    frame-by-frame for a given file.

    `start_part_number` continues numbering after any already-merged parts
    being preserved (see prune_and_collect) rather than always starting at 1.

    Files ffprobe couldn't read a duration for are listed separately rather
    than silently dropped, since the real run would also skip them but only
    discover that after individually opening each file.
    """
    part_number = start_part_number
    current_batch = []
    current_duration = 0.0
    unknown = []

    def flush():
        nonlocal part_number, current_batch, current_duration
        if not current_batch:
            return
        filename = f"{base_name}_part{part_number}{ext}"
        mins, secs = divmod(int(current_duration), 60)
        print(f"\n  Part {part_number}: {filename}  (~{mins}m{secs:02d}s, {len(current_batch)} clips)")
        for p in current_batch:
            print(f"    - {os.path.basename(p)}")
        part_number += 1
        current_batch = []
        current_duration = 0.0

    for path in video_paths:
        duration = durations.get(path)
        if duration is None or duration <= 0:
            unknown.append(path)
            continue
        if current_batch and current_duration + duration > max_part_seconds:
            flush()
        current_batch.append(path)
        current_duration += duration
        if duration >= max_part_seconds:
            flush()
    flush()

    if unknown:
        print(f"\n  Note: {len(unknown)} file(s) had no readable duration via ffprobe and "
              f"would be skipped during a real run: "
              f"{', '.join(os.path.basename(p) for p in unknown)}")

    final_part_number = part_number - 1
    stale = existing_part_numbers(output_dir or '.', base_name, ext)
    orphaned = sorted((p for n, p in stale.items() if n > final_part_number))
    if orphaned:
        print(f"\n  Note: a real run would also remove {len(orphaned)} stale part file(s) "
              f"no longer tracked as valid: "
              f"{', '.join(os.path.basename(p) for p in orphaned)}")

    print("\nDry run only - no files were written. Re-run without --dry-run to encode.")





def cleanup_stale_own_artifacts(base_name, ext, manifest_file):
    """Remove this target's stale write artifacts after taking the output lock."""
    candidates = [
        f"{base_name}.partial{ext}",
        f"{manifest_file}.tmp",
    ]
    for path in candidates:
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass


def validate_merged_part(path, expected_duration):
    """Fail before commit if ffprobe cannot read a plausible merged duration."""
    _created, actual_duration = probe_metadata(path)
    if actual_duration is None or actual_duration <= 0:
        raise RuntimeError(
            f"Merged part '{os.path.basename(path)}' has no readable duration; refusing to record it."
        )
    tolerance = max(2.0, expected_duration * 0.1)
    if abs(actual_duration - expected_duration) > tolerance:
        raise RuntimeError(
            f"Merged part '{os.path.basename(path)}' duration {actual_duration:.1f}s does not match "
            f"the expected {expected_duration:.1f}s (tolerance {tolerance:.1f}s); refusing to record it."
        )


def rebuild_backup_path(base_name):
    """Directory used to preserve the previous output set during --rebuild."""
    return f"{base_name}.rebuild_backup"


def prepare_rebuild_backup(base_name, manifest_file, preexisting_parts):
    """
    Move the old manifest/parts aside using same-filesystem renames before a
    destructive rebuild starts. If the process later fails or is killed, the
    previous complete outputs remain recoverable in this directory.
    """
    backup_dir = rebuild_backup_path(base_name)
    if os.path.exists(backup_dir):
        raise ManifestError(
            f"rebuild recovery directory already exists: '{backup_dir}'. "
            "A previous rebuild may have been interrupted; inspect/recover it before continuing."
        )

    sources = []
    if os.path.isfile(manifest_file):
        sources.append(manifest_file)
    sources.extend(path for _, path in sorted(preexisting_parts.items()) if os.path.isfile(path))
    if not sources:
        return None

    os.makedirs(backup_dir)
    moved = []
    try:
        for source in sources:
            destination = os.path.join(backup_dir, os.path.basename(source))
            os.replace(source, destination)
            moved.append((source, destination))
        info = {
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "original_base": os.path.abspath(base_name),
            "files": [os.path.basename(dst) for _, dst in moved],
            "reason": "Safety backup created automatically before --rebuild",
        }
        with open(os.path.join(backup_dir, "RECOVERY_INFO.json"), "w", encoding="utf-8") as f:
            json.dump(info, f, indent=2)
        return backup_dir
    except Exception as e:
        # Best-effort rollback if preparing the backup itself fails. Nothing has
        # been overwritten yet, so restoring moved files is safe when possible.
        rollback_errors = []
        for source, destination in reversed(moved):
            try:
                if os.path.exists(destination) and not os.path.exists(source):
                    os.replace(destination, source)
            except OSError as restore_error:
                rollback_errors.append(str(restore_error))
        try:
            if os.path.isdir(backup_dir) and not os.listdir(backup_dir):
                os.rmdir(backup_dir)
        except OSError:
            pass
        detail = f"; rollback issues: {'; '.join(rollback_errors)}" if rollback_errors else ""
        raise ManifestError(f"could not prepare rebuild recovery backup: {e}{detail}") from e


def restore_rebuild_backup_if_pristine(backup_dir, base_name, manifest_file, ext):
    """
    Restore a rebuild backup only when the failed attempt produced no numbered
    parts and no new manifest. Otherwise leave both states for explicit manual
    recovery rather than guessing which set the user wants.
    """
    if not backup_dir or not os.path.isdir(backup_dir):
        return False
    if existing_part_numbers(os.path.dirname(base_name) or ".", base_name, ext):
        return False
    if os.path.exists(manifest_file):
        return False

    restored = 0
    for name in os.listdir(backup_dir):
        if name == "RECOVERY_INFO.json":
            continue
        source = os.path.join(backup_dir, name)
        destination = os.path.join(os.path.dirname(base_name) or ".", name)
        if os.path.isfile(source) and not os.path.exists(destination):
            os.replace(source, destination)
            restored += 1
    try:
        shutil.rmtree(backup_dir)
    except OSError:
        pass
    return restored > 0


def discard_rebuild_backup(backup_dir):
    """Delete the preserved old set only after a rebuild fully completes."""
    if not backup_dir:
        return
    try:
        shutil.rmtree(backup_dir)
    except OSError as e:
        print(
            f"Warning: rebuild succeeded, but the old recovery backup could not be removed: "
            f"'{backup_dir}' ({e}). Verify the new outputs, then remove that backup manually."
        )

def _windows_pid_is_alive(pid):
    """Best-effort Windows process check without sending a signal."""
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # ERROR_INVALID_PARAMETER is the normal "PID does not exist" result.
            # Access denied (or any other uncertainty) must fail closed: treating
            # an inaccessible *live* process as dead could let a second merger
            # reclaim its lock and write the same outputs concurrently.
            ERROR_INVALID_PARAMETER = 87
            return ctypes.get_last_error() != ERROR_INVALID_PARAMETER
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True  # Unknown: fail closed and assume it may still be alive.
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return True  # Unknown: fail closed.


def _pid_is_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return True
    if pid <= 0:
        return True
    if os.name == "nt":
        return _windows_pid_is_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _read_lock_info(lock_path):
    try:
        with open(lock_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def acquire_output_lock(base_name):
    """
    Atomically acquire a per-output lock so two merger processes cannot mutate
    the same manifest/part set concurrently. Stale same-host locks are removed
    automatically only when their recorded process is definitely no longer
    running. Unknown/malformed/remote-host locks fail closed.
    """
    lock_path = f"{base_name}.lock"
    host = socket.gethostname()

    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            info = _read_lock_info(lock_path)
            lock_host = info.get("host")
            lock_pid = info.get("pid")
            if lock_host == host and lock_pid is not None and not _pid_is_alive(lock_pid):
                try:
                    os.remove(lock_path)
                    print(f"Removed stale merger lock '{lock_path}' from process {lock_pid}.")
                    continue
                except OSError as e:
                    raise SystemExit(
                        f"A stale lock appears to exist at '{lock_path}', but it could not be removed: {e}"
                    ) from e

            details = []
            if lock_pid is not None:
                details.append(f"PID {lock_pid}")
            if lock_host:
                details.append(f"host {lock_host}")
            owner = ", ".join(details) or "unknown owner"
            raise SystemExit(
                f"Another merge may already be using this output ({owner}). "
                f"Refusing concurrent access to protect the manifest and part files. "
                f"If no merge is running and this is a stale lock, inspect/remove '{lock_path}' manually."
            )
        except OSError as e:
            raise SystemExit(f"Cannot create merger lock '{lock_path}': {e}") from e

        try:
            payload = {
                "pid": os.getpid(),
                "host": host,
                "started_utc": datetime.now(timezone.utc).isoformat(),
            }
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            return lock_path
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.remove(lock_path)
            except OSError:
                pass
            raise


def release_output_lock(lock_path):
    try:
        info = _read_lock_info(lock_path)
        if info and info.get("pid") not in (None, os.getpid()):
            return
        os.remove(lock_path)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"Warning: could not remove merger lock '{lock_path}': {e}")


@contextmanager
def output_lock(base_name):
    lock_path = acquire_output_lock(base_name)
    try:
        yield
    finally:
        release_output_lock(lock_path)


def positive_worker_count(value):
    """argparse type: worker counts must be positive integers."""
    try:
        parsed = int(value)
    except (TypeError, ValueError) as e:
        raise argparse.ArgumentTypeError("workers must be a positive integer") from e
    if parsed < 1:
        raise argparse.ArgumentTypeError("workers must be at least 1")
    return parsed


def parse_args():
    parser = argparse.ArgumentParser(
        description="Merge video clips chronologically (by embedded recording "
                     "timestamp) into parts capped at a max duration."
    )
    parser.add_argument("-d", "--directory",
                         help="Directory containing video files. Prompted for if omitted.")
    parser.add_argument("-o", "--output",
                         help="Output path, e.g. merged.mp4. Prompted for if omitted.")
    parser.add_argument("-r", "--recursive", action="store_true",
                         help="Also search subdirectories for video files.")
    parser.add_argument("-n", "--dry-run", action="store_true",
                         help="Preview the planned output parts without writing or encoding anything.")
    parser.add_argument("--verify", action="store_true",
                         help="Check every found clip for truncation/corruption via a full "
                              "decode pass, and report problems without merging anything.")
    parser.add_argument("--detect-freezes", action="store_true",
                         help="Diagnostic only: report long near-static picture stretches. This cannot "
                              "distinguish a real freeze from normal inactivity or a paused screen.")
    parser.add_argument("--freeze-min-duration", type=float, default=5.0,
                         help="Minimum length in seconds for a near-static stretch to be reported "
                              "(default: 5).")
    parser.add_argument("--no-preflight", action="store_true",
                         help="Skip the automatic pre-merge corruption/truncation check and merge "
                              "clips as-is (the check is on by default).")
    parser.add_argument("--workers", type=positive_worker_count, default=None,
                         help="Worker count for metadata scans and validation. If omitted, "
                              "metadata uses the executor default while full-video validation "
                              "is conservatively capped at 4 concurrent decoders.")
    parser.add_argument("--max-part-seconds", type=positive_worker_count, default=DEFAULT_MAX_PART_SECONDS,
                        help="Maximum seconds per output part (default: 1200).")
    parser.add_argument("--rebuild", action="store_true",
                         help="Ignore the merge-tracking manifest and reprocess every clip from "
                              "scratch, renumbering parts starting at 1.")
    return parser.parse_args()


def _run_merge_locked(args, directory, video_paths, output, base_name, ext, output_dir):
    max_part_seconds = args.max_part_seconds
    if max_part_seconds < 1:
        raise SystemExit("--max-part-seconds must be at least 1.")
    own_outputs = [p for p in video_paths if is_own_output(p, output, base_name, ext)]
    if own_outputs:
        own_set = set(own_outputs)
        video_paths = [p for p in video_paths if p not in own_set]
        print(f"Excluded {len(own_outputs)} file(s) that belong to this output target:")
        for path in own_outputs[:10]:
            print(f"  - {path}")
        if len(own_outputs) > 10:
            print(f"  ... and {len(own_outputs) - 10} more")

    if not video_paths:
        print("No video files found after excluding this script's own previous output.")
        return

    # Snapshot numbered outputs before any mutation. In normal incremental mode
    # the manifest must account for all of them. In --rebuild mode this snapshot
    # is the only set eligible for stale-file cleanup after a successful rebuild;
    # files that appear later are never guessed to be disposable.
    pending_rebuild_backup = rebuild_backup_path(base_name)
    m_path = manifest_path(base_name)

    if args.dry_run and (
        os.path.exists(transaction_path(base_name)) or os.path.isdir(pending_rebuild_backup)
    ):
        raise SystemExit(
            "An earlier run was interrupted and needs recovery, which moves files. "
            "A dry run won't do that. Run again without --dry-run to recover."
        )

    try:
        if recover_part_commit(base_name):
            print("Recovered a part/manifest commit interrupted by an earlier run.")
    except ManifestError as e:
        raise SystemExit(f"Unsafe merge state: {e}") from e

    # Only clear leftover write artifacts after recovery has consumed any staged
    # files; deleting them earlier would destroy the data needed to finish or
    # roll back an interrupted two-rename commit.
    if not args.dry_run:
        cleanup_stale_own_artifacts(base_name, ext, m_path)

    if os.path.isdir(pending_rebuild_backup):
        if restore_rebuild_backup_if_pristine(pending_rebuild_backup, base_name, m_path, ext):
            print("Restored the previous output set left by an interrupted rebuild.")
        else:
            same_files, missing_current = rebuild_backup_matches_current(
                pending_rebuild_backup, base_name, m_path, ext
            )
            if same_files and missing_current:
                restored = restore_missing_from_rebuild_backup(pending_rebuild_backup, base_name)
                print(f"Restored {restored} missing current output file(s) from the interrupted rebuild backup.")
                discard_rebuild_backup(pending_rebuild_backup)
            elif same_files:
                discard_rebuild_backup(pending_rebuild_backup)
                print("Removed a rebuild backup that matched the completed current output set.")
            else:
                raise SystemExit(
                    f"Interrupted rebuild recovery data exists at '{pending_rebuild_backup}'. "
                    "Current outputs do not match the backup, so refusing to guess. Inspect/restore the backup, "
                    "remove it deliberately, or choose a different output target."
                )
    if args.rebuild:
        ensure_rebuild_is_safe(m_path, output_dir, base_name, ext, directory, video_paths)

    try:
        manifest = load_manifest_for_run(m_path, output_dir, base_name, ext, rebuild=args.rebuild)
        covered, start_after, latest_existing_time = (
            ({}, 0, None) if args.rebuild else prune_and_collect(manifest, output_dir)
        )
    except ManifestError as e:
        raise SystemExit(
            f"Unsafe merge state: {e}\n"
            "No existing output part has been overwritten or deleted by this run."
        ) from e
    # Snapshot numbered outputs only after transaction/rebuild recovery, so a
    # recovered part is included in the trusted set and in any rebuild backup.
    preexisting_parts = existing_part_numbers(output_dir or ".", base_name, ext)
    if args.rebuild and preexisting_parts:
        print(
            f"Rebuild requested: {len(preexisting_parts)} existing numbered output part(s) "
            "will be preserved in an automatic recovery backup before new parts are written."
        )

    def is_covered(p):
        rel, current = clip_fingerprint(p, directory)
        if current is None:
            return False
        stored = covered.get(rel)
        # Backward compatibility with v1 manifests that stored only file size.
        if isinstance(stored, int):
            return stored == current["size"]
        return (
            isinstance(stored, dict)
            and stored.get("size") == current["size"]
            and stored.get("mtime_ns") == current["mtime_ns"]
        )

    changed = sorted(
        rel for p in video_paths
        for rel, _ in [clip_fingerprint(p, directory)]
        if rel in covered and not is_covered(p)
    )
    if changed:
        listing = "\n".join(f"  - {rel}" for rel in changed)
        raise SystemExit(
            f"{len(changed)} clip(s) changed (size or modified time) since they were merged:\n"
            f"{listing}\n"
            "They are already in an existing part, so appending them would duplicate footage. "
            "Nothing was written. If only the modified time changed, restore it. "
            "If the footage really changed, re-run with --rebuild and the full source set."
        )

    before_skip = len(video_paths)
    video_paths = [p for p in video_paths if not is_covered(p)]
    skipped_covered = before_skip - len(video_paths)
    if skipped_covered:
        print(f"Skipping {skipped_covered} clip(s) already merged into an existing part.")

    if not video_paths:
        print("Nothing new to merge - all found clips are already covered by existing parts.")
        if args.dry_run:
            print("Dry run only - no files were written, replaced, or deleted.")
        return

    print("Reading embedded timestamps to determine chronological order...")
    video_paths, stats, durations, timestamps = scan_videos(video_paths, workers=args.workers)
    print(f"Found {len(video_paths)} clips "
          f"({stats['metadata']} with embedded timestamps, "
          f"{stats['fallback']} using file-modified time).")

    if latest_existing_time is not None and video_paths:
        earliest_new = timestamps[video_paths[0]]
        if earliest_new < latest_existing_time:
            print(
                "\nCannot safely append: at least one new clip belongs earlier than "
                "footage already present in existing parts. Appending it would break "
                "chronological order. Re-run with --rebuild and the full source set."
            )
            raise SystemExit(1)

    if args.dry_run:
        preview_batches(video_paths, durations, base_name, ext, output_dir, start_after + 1, max_part_seconds)
        return

    if not args.no_preflight:
        if not preflight_check(video_paths, workers=args.workers):
            raise SystemExit(1)

    rebuild_backup = None
    if args.rebuild:
        try:
            rebuild_backup = prepare_rebuild_backup(base_name, m_path, preexisting_parts)
        except ManifestError as e:
            raise SystemExit(f"Cannot start rebuild safely: {e}") from e
        if rebuild_backup:
            print(f"Preserved previous output set in: {rebuild_backup}")

    current_batch = []
    current_duration = 0.0
    part_number = start_after + 1
    parts_written = 0

    def snapshot_fingerprints(batch_paths):
        fingerprints = dict(clip_fingerprint(p, directory) for p in batch_paths)
        unreadable = [rel for rel, fp in fingerprints.items() if fp is None]
        if unreadable:
            raise RuntimeError(
                "Could not snapshot source file metadata before writing: " + ", ".join(unreadable)
            )
        return fingerprints

    def flush_current_batch():
        nonlocal current_batch, current_duration, part_number, parts_written
        if not current_batch:
            return
        filename = f"{base_name}_part{part_number}{ext}"
        if not args.rebuild and os.path.exists(filename):
            raise RuntimeError(
                f"Unexpected output file appeared during the run: '{filename}'. "
                "Refusing to overwrite it."
            )

        before_fingerprints = snapshot_fingerprints(current_batch)
        write_mode, staged_part = write_part_to_staging(current_batch, filename)
        after_fingerprints = snapshot_fingerprints(current_batch)
        if after_fingerprints != before_fingerprints:
            # The encoded part cannot be trusted to represent the fingerprint we
            # would store. In incremental mode the file is newly-created and can
            # be safely removed; rebuild is explicitly destructive, so leave it
            # for inspection but do not record it as complete.
            try:
                if os.path.exists(staged_part):
                    os.remove(staged_part)
            except OSError:
                pass
            raise RuntimeError(
                "One or more source clips changed while their output part was being written. "
                "The part was not recorded as complete; stop recording/syncing those files and retry."
            )

        batch_times = [timestamps[p] for p in current_batch]
        manifest["parts"][str(part_number)] = {
            "filename": os.path.basename(filename),
            "clips": before_fingerprints,
            "start_time": min(batch_times).astimezone(timezone.utc).isoformat(),
            "end_time": max(batch_times).astimezone(timezone.utc).isoformat(),
            "write_mode": write_mode,
        }
        validate_merged_part(staged_part, current_duration)
        staged_manifest = save_manifest_to_staging(m_path, manifest)
        try:
            tx_path = begin_part_commit(
                base_name, m_path, manifest, staged_manifest, staged_part, filename
            )
            os.replace(staged_part, filename)
            os.replace(staged_manifest, m_path)
            os.remove(tx_path)
        except Exception:
            # Leave the journal and staged files intact. The next run's recovery
            # pass finishes or rolls back the two renames deterministically.
            raise
        parts_written += 1
        current_batch = []
        current_duration = 0.0
        part_number += 1

    skipped_invalid_duration = []
    for video in video_paths:
        duration = durations.get(video)
        if duration is None or duration <= 0:
            skipped_invalid_duration.append(video)
            print(f"Skipping '{os.path.basename(video)}': no valid duration was reported by ffprobe.")
            continue

        if current_batch and current_duration + duration > max_part_seconds:
            flush_current_batch()

        current_batch.append(video)
        current_duration += duration

        # A single source clip can still exceed the part limit because this
        # merger never cuts source clips in the middle. Flush it immediately so
        # it remains isolated rather than making the following part oversized.
        if duration >= max_part_seconds:
            flush_current_batch()

    flush_current_batch()

    if args.rebuild:
        if skipped_invalid_duration:
            print(
                f"\nRebuild did not include {len(skipped_invalid_duration)} source clip(s) with unreadable "
                "duration. The previous output set will NOT be discarded."
            )
            if parts_written == 0 and rebuild_backup and restore_rebuild_backup_if_pristine(
                rebuild_backup, base_name, m_path, ext
            ):
                print("Restored the previous output set because no replacement part completed.")
            elif rebuild_backup:
                print(f"Previous outputs remain preserved in '{rebuild_backup}' for manual recovery.")
        elif parts_written > 0:
            # The new manifest has been persisted after every completed part and
            # the full source loop finished. Only now discard the old output set.
            discard_rebuild_backup(rebuild_backup)
        elif rebuild_backup:
            if restore_rebuild_backup_if_pristine(rebuild_backup, base_name, m_path, ext):
                print("\nRebuild produced no completed parts; restored the previous output set.")
            else:
                print(
                    f"\nRebuild produced no completed parts. Previous outputs remain preserved in "
                    f"'{rebuild_backup}' for manual recovery."
                )



def main():
    configure_console_streams()
    args = parse_args()

    missing = [exe for exe in ("ffmpeg", "ffprobe") if shutil.which(exe) is None]
    if missing:
        raise SystemExit(
            "Missing required executable(s) on PATH: " + ", ".join(missing) +
            ". Install FFmpeg with ffprobe and ensure both are available from the terminal."
        )

    directory = (args.directory or
                 input("Enter the directory containing video files: ")).strip().strip('"\'')

    video_paths = list(find_videos(directory, recursive=args.recursive))
    if not video_paths:
        print("No video files found in the specified directory.")
        return

    if args.verify:
        # With a target given, check the same sources a merge would use.
        target = (args.output or "").strip().strip('"\'')
        if target:
            base_name, ext = os.path.splitext(target)
            video_paths = [
                p for p in video_paths
                if not is_own_output(p, target, base_name, ext or ".mp4")
            ]
            if not video_paths:
                print("No video files found after excluding this script's own previous output.")
                return
        if not verify_library(video_paths, workers=args.workers):
            raise SystemExit(1)
        return

    if args.detect_freezes:
        scan_for_freezes(video_paths, min_duration=args.freeze_min_duration, workers=args.workers)
        return

    output = (args.output or
              input("Enter the output path: ")).strip().strip('"\'')
    if not output:
        raise SystemExit("Output path cannot be empty.")

    # Validate before any ffprobe scanning or encoding work starts, so a typo'd
    # extension fails immediately instead of after minutes of processing.
    base_name, ext = os.path.splitext(output)
    if not ext:
        ext = '.mp4'
    elif ext.lower() not in SUPPORTED_OUTPUT_EXTENSIONS:
        raise SystemExit(
            f"Unsupported output extension '{ext}'. "
            f"Supported: {', '.join(SUPPORTED_OUTPUT_EXTENSIONS)}"
        )
    if not os.path.basename(base_name):
        raise SystemExit("Output path must include a filename/base name, not only a directory or extension.")
    output_dir = os.path.dirname(output)
    if output_dir and not args.dry_run:
        try:
            os.makedirs(output_dir, exist_ok=True)
        except OSError as e:
            raise SystemExit(f"Cannot create output directory '{output_dir}': {e}")

    if args.dry_run:
        # Dry-run is read-only, but when the target directory already exists it
        # still takes the same coordination lock so the preview cannot race a
        # real process that is changing the manifest/part set underneath it.
        target_dir = output_dir or "."
        if os.path.isdir(target_dir):
            with output_lock(base_name):
                _run_merge_locked(args, directory, video_paths, output, base_name, ext, output_dir)
        else:
            _run_merge_locked(args, directory, video_paths, output, base_name, ext, output_dir)
        return

    with output_lock(base_name):
        _run_merge_locked(args, directory, video_paths, output, base_name, ext, output_dir)


if __name__ == "__main__":
    main()
