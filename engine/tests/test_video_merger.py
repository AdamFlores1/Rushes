"""End-to-end regression tests: tiny real clips, real FFmpeg, the real CLI."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "video_merger.py"


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def clip(path, hour, size="320x240", tones=(440,), seconds=2):
    args = ["-f", "lavfi", "-i", f"testsrc=size={size}:rate=30:duration={seconds}"]
    for tone in tones:
        args += ["-f", "lavfi", "-i", f"sine=f={tone}:duration={seconds}"]
    for index in range(len(tones) + 1):
        args += ["-map", index]
    ff(*args, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
       "-metadata", f"creation_time=2026-01-01T{hour:02}:00:00Z", path)


def probe(path, select, entries):
    return subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", select, "-show_entries", f"stream={entries}",
         "-of", "csv=p=0", str(path)], text=True,
    ).split()


@pytest.fixture
def dirs(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    out.mkdir()
    return src, out


def merge(dirs, *extra):
    src, out = dirs
    return subprocess.run(
        [sys.executable, str(SCRIPT), "-d", str(src), "-o", str(out / "merged.mp4"), *extra],
        capture_output=True, text=True,
    )


def snapshot(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_rebuild_refuses_when_merged_sources_are_gone(dirs):
    src, out = dirs
    clip(src / "a.mp4", 10)
    assert merge(dirs).returncode == 0
    before = snapshot(out)
    (src / "a.mp4").unlink()
    clip(src / "older.mp4", 8)

    result = merge(dirs, "--rebuild")

    assert result.returncode != 0
    assert "a.mp4" in result.stderr
    assert snapshot(out) == before


def test_rebuild_refuses_when_source_was_replaced_under_same_name(dirs):
    src, out = dirs
    clip(src / "a.mp4", 10)
    assert merge(dirs).returncode == 0
    before = snapshot(out)
    clip(src / "a.mp4", 10, seconds=3)

    assert merge(dirs, "--rebuild").returncode != 0
    assert snapshot(out) == before


def test_rebuild_refuses_without_a_manifest(dirs):
    src, out = dirs
    clip(src / "a.mp4", 10)
    assert merge(dirs).returncode == 0
    (out / "merged.manifest.json").unlink()
    before = snapshot(out)

    assert merge(dirs, "--rebuild").returncode != 0
    assert snapshot(out) == before


def test_rebuild_works_with_full_source_set(dirs):
    src, out = dirs
    clip(src / "a.mp4", 10)
    assert merge(dirs).returncode == 0
    clip(src / "older.mp4", 8)

    result = merge(dirs, "--rebuild")

    assert result.returncode == 0, result.stderr
    assert "older.mp4" in (out / "merged.manifest.json").read_text()
    assert not (out / "merged.rebuild_backup").exists()


def test_touched_source_is_not_merged_twice(dirs):
    src, out = dirs
    clip(src / "a.mp4", 10)
    assert merge(dirs).returncode == 0
    before = snapshot(out)
    stat = (src / "a.mp4").stat()
    os.utime(src / "a.mp4", ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))

    result = merge(dirs)

    assert result.returncode != 0
    assert "changed" in result.stderr
    assert snapshot(out) == before
    os.utime(src / "a.mp4", ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert merge(dirs).returncode == 0


def test_stream_copy_keeps_every_audio_track(dirs):
    src, out = dirs
    clip(src / "obs.mp4", 10, tones=(300, 900))

    result = merge(dirs)

    assert result.returncode == 0, result.stderr
    assert "stream copy" in result.stdout
    assert len(probe(out / "merged_part1.mp4", "a", "index")) == 2


def test_reencode_keeps_every_audio_track(dirs):
    src, out = dirs
    clip(src / "a.mp4", 10, tones=(300, 900))
    clip(src / "b.mp4", 11, size="426x240", tones=(300,))

    result = merge(dirs)

    assert result.returncode == 0, result.stderr
    assert "CRF 19" in result.stdout
    part = out / "merged_part1.mp4"
    assert len(probe(part, "a", "index")) == 2

    def peak(start):
        log = subprocess.run(
            ["ffmpeg", "-hide_banner", "-ss", str(start), "-t", "1", "-i", str(part),
             "-map", "0:a:1", "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, check=True,
        ).stderr
        return float(log.split("max_volume:")[1].split("dB")[0])

    assert peak(0.5) > -40  # the mic is there during the clip that has one
    assert peak(2.6) < -50  # and silent during the clip that doesn't


# Two different sizes force a re-encode; a single small clip may be stream-copied,
# depending on which codecs the installed FFmpeg can put in an MP4.
@pytest.mark.parametrize("sizes", [["2704x1520"], ["321x241", "301x221"]])
def test_reencode_output_is_even_yuv420p(dirs, sizes):
    src, out = dirs
    for index, size in enumerate(sizes):
        ff("-f", "lavfi", "-i", f"testsrc=size={size}:rate=10:duration=1", "-c:v", "ffv1",
           src / f"odd{index}.mkv")

    result = merge(dirs)

    assert result.returncode == 0, result.stderr
    assert "CRF 19" in result.stdout
    width, height, pix_fmt = probe(out / "merged_part1.mp4", "v:0", "width,height,pix_fmt")[0].split(",")
    assert int(width) % 2 == 0 and int(height) % 2 == 0
    assert pix_fmt == "yuv420p"


def test_dry_run_does_not_recover_an_interrupted_rebuild(dirs):
    src, out = dirs
    clip(src / "a.mp4", 10)
    assert merge(dirs).returncode == 0
    backup = out / "merged.rebuild_backup"
    backup.mkdir()
    for name in ("merged_part1.mp4", "merged.manifest.json"):
        shutil.move(out / name, backup / name)
    before = snapshot(out)

    result = merge(dirs, "--dry-run")

    assert result.returncode != 0
    assert snapshot(out) == before


def test_failed_preflight_exits_nonzero(dirs):
    src, _ = dirs
    (src / "broken.mp4").write_bytes(b"not a video")
    assert merge(dirs).returncode == 1
    assert merge(dirs, "--verify").returncode == 1


def test_out_of_order_clip_exits_nonzero(dirs):
    src, _ = dirs
    clip(src / "a.mp4", 10)
    assert merge(dirs).returncode == 0
    clip(src / "older.mp4", 8)
    result = merge(dirs)
    assert result.returncode == 1
    assert "Cannot safely append" in result.stdout
