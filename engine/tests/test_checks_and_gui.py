"""Regression tests: false decode failures and the GUI's job pipeline."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "engine" / "video_merger.py"
sys.path.insert(0, str(ROOT))


def jittery_clip(path):
    """A healthy clip with one timestamp nudged early, which FFmpeg's null muxer complains about."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=4",
         "-vf", "settb=1/90000,setpts='if(eq(N,60),PTS-2700,PTS)'", "-fps_mode", "passthrough",
         "-enc_time_base", "1/90000", "-video_track_timescale", "90000",
         "-c:v", "libx264", "-bf", "0", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )


def engine(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)


def test_verify_accepts_a_clip_with_only_a_muxer_timestamp_warning(tmp_path):
    jittery_clip(tmp_path / "a.mp4")
    result = engine("-d", tmp_path, "--verify")
    assert result.returncode == 0, result.stdout


def test_merge_accepts_a_clip_with_only_a_muxer_timestamp_warning(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    out.mkdir()
    jittery_clip(src / "a.mp4")
    result = engine("-d", src, "-o", out / "merged.mp4")
    assert result.returncode == 0, result.stdout
    assert (out / "merged_part1.mp4").is_file()


def test_verify_skips_previous_outputs_of_the_target(tmp_path):
    jittery_clip(tmp_path / "a.mp4")
    (tmp_path / "merged_part1.mp4").write_bytes(b"not a video")
    result = engine("-d", tmp_path, "-o", tmp_path / "merged.mp4", "--verify")
    assert result.returncode == 0, result.stdout


def pipeline(tmp_path, *, verify, recursive, on_stream=None):
    """Run the GUI's job pipeline with the engine process replaced by a recorder."""
    import run_gui

    app = run_gui.RushesGUI.__new__(run_gui.RushesGUI)
    app._run_input = str(tmp_path)
    app._run_output = str(tmp_path)
    app._run_out_path = str(tmp_path / "merged.mp4")
    app._run_verify = verify
    app._run_recursive = recursive
    app._run_max_seconds = 1200
    app._cancel_requested = False
    app._proc = None
    app._post = lambda *a: None
    commands = []
    app._spawn = lambda cmd: commands.append(cmd) or object()

    def stream(proc, phase, signals, written):
        if on_stream:
            on_stream(app, written)
        return 0

    app._stream_process = stream
    return app._run_pipeline(), commands


def test_gui_verify_looks_at_the_same_clips_as_the_merge(tmp_path):
    _, (verify, merge) = pipeline(tmp_path, verify=True, recursive=True)
    assert "-r" in verify and "-r" in merge
    assert verify[verify.index("-o") + 1] == merge[merge.index("-o") + 1]


def test_gui_cancel_reports_parts_that_were_already_finished(tmp_path):
    done, pending = tmp_path / "merged_part1.mp4", tmp_path / "merged_part2.mp4"

    def cancel_during_part_two(app, written):
        done.write_bytes(b"x")
        written.extend([str(done), str(pending)])
        app._cancel_requested = True

    result, _ = pipeline(tmp_path, verify=False, recursive=False, on_stream=cancel_during_part_two)
    assert result == {"kind": "cancelled", "parts": [str(done)]}


# Everything the engine can leave behind for a part it was still writing.
HALF_WRITTEN = [
    "merged_part2.partial.mp4",
    "merged_part2.partial.audio.mp4",
    "merged_part2.partialTEMP_MPY_wvf_snd.mp4",
    "merged_part2.partial.mp4.k3j2.ffconcat",
]
HALF_WRITTEN_DIR = "merged_part2.partial.mp4.q9w8"
UNRELATED = ["merged_part1.mp4", "merged_part3.partial.mp4", "other_part2.partial.mp4", "holiday.partial.mp4"]


def write_leftovers(folder):
    for name in HALF_WRITTEN + UNRELATED:
        (folder / name).write_bytes(b"x")
    (folder / HALF_WRITTEN_DIR).mkdir()
    (folder / HALF_WRITTEN_DIR / "track0.wav").write_bytes(b"x")


def test_gui_cancel_removes_only_the_half_written_files(tmp_path):
    def cancel_mid_write(app, written):
        write_leftovers(tmp_path)
        written.append(str(tmp_path / "merged_part2.mp4"))
        app._cancel_requested = True

    pipeline(tmp_path, verify=False, recursive=False, on_stream=cancel_mid_write)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(UNRELATED)


def test_gui_close_mid_merge_removes_the_half_written_files(tmp_path, monkeypatch):
    import run_gui

    write_leftovers(tmp_path)
    monkeypatch.setattr(run_gui.messagebox, "askyesno", lambda *a, **k: True)
    app = run_gui.RushesGUI.__new__(run_gui.RushesGUI)
    app._running = True
    app._proc = None
    app._written_parts = [str(tmp_path / "merged_part2.mp4")]
    left_when_window_closed = []
    app.root = type("Root", (), {
        "destroy": lambda self: left_when_window_closed.extend(p.name for p in tmp_path.iterdir())
    })()

    app._on_close()
    assert sorted(left_when_window_closed) == sorted(UNRELATED)


def reencode_recording_temporaries(tmp_path, monkeypatch):
    """Re-encode a part while the working directory is elsewhere; return where temporaries went."""
    sys.path.insert(0, str(SCRIPT.parent))
    import video_merger
    from moviepy.audio.AudioClip import AudioClip

    out, elsewhere = tmp_path / "out", tmp_path / "elsewhere"
    out.mkdir()
    elsewhere.mkdir()
    clips = []
    for name in ("a.mp4", "b.mp4"):
        clips.append(str(tmp_path / name))
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15:duration=1",
             "-f", "lavfi", "-i", "sine=duration=1", "-map", "0:v", "-map", "1:a", "-map", "1:a",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", clips[-1]],
            check=True,
        )

    seen = []
    write_audiofile = AudioClip.write_audiofile
    run = video_merger.subprocess.run
    mkdtemp = video_merger.tempfile.mkdtemp

    def spy_audio(self, filename, *args, **kwargs):
        seen.append(Path(filename).resolve())
        return write_audiofile(self, filename, *args, **kwargs)

    def spy_run(command, *args, **kwargs):
        if "concat" in command and str(command[command.index("-i") + 1]).endswith(".ffconcat"):
            seen.append(Path(command[command.index("-i") + 1]).resolve())
        return run(command, *args, **kwargs)

    def spy_mkdtemp(*args, **kwargs):
        seen.append(Path(mkdtemp(*args, **kwargs)).resolve())
        return str(seen[-1])

    monkeypatch.setattr(AudioClip, "write_audiofile", spy_audio)
    monkeypatch.setattr(video_merger.subprocess, "run", spy_run)
    monkeypatch.setattr(video_merger.tempfile, "mkdtemp", spy_mkdtemp)
    # Make stream copy run (so its concat list is created) and then be rejected.
    monkeypatch.setattr(video_merger, "_stream_copy_frame_exact", lambda *a: False)
    monkeypatch.chdir(elsewhere)

    video_merger.write_part_to_staging(clips, str(out / "merged_part1.mp4"))
    return out, seen


def test_engine_temporaries_sit_beside_the_part_and_carry_its_name(tmp_path, monkeypatch):
    out, seen = reencode_recording_temporaries(tmp_path, monkeypatch)
    assert len(seen) >= 3, seen
    for path in seen:
        top = path.relative_to(out.resolve()).parts[0]  # raises if written anywhere else
        assert top.startswith(("merged_part1.partial.", "merged_part1.partialTEMP_MPY_")), path


def cut_mid_group(folder, name, source):
    """End a clip as OBS does here: on a P-frame whose B-frames were never written, past its stated duration."""
    full, cut = folder / f"full_{name}", folder / name
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"{source}=size=320x180:rate=60:duration=3",
         "-f", "lavfi", "-t", "1.9", "-i", "sine=sample_rate=48000", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-bf", "3", "-x264-params", "b-pyramid=none:b-adapt=0:scenecut=0", "-c:a", "aac", str(full)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(full), "-c", "copy", "-frames:v", "122",
         "-t", str(122 / 60), str(cut)],
        check=True,
    )
    return str(cut)


def load_engine():
    sys.path.insert(0, str(SCRIPT.parent))
    import video_merger

    return video_merger


def test_join_check_accepts_clips_whose_timestamps_overlap_by_a_frame(tmp_path):
    vm = load_engine()
    clips = [cut_mid_group(tmp_path, "a.mp4", "testsrc2"), cut_mid_group(tmp_path, "b.mp4", "testsrc")]
    profiles = [vm.probe_stream_profile(c) for c in clips]
    assert vm.try_stream_copy(clips, str(tmp_path / "joined.mp4"), profiles)


def test_join_check_still_rejects_the_wrong_frames_after_the_join(tmp_path):
    vm = load_engine()
    a, b, other = (cut_mid_group(tmp_path, n, s) for n, s in
                   (("a.mp4", "testsrc2"), ("b.mp4", "testsrc"), ("c.mp4", "smptehdbars")))
    joined, listing = str(tmp_path / "joined.mp4"), tmp_path / "list.ffconcat"
    listing.write_text("".join(f"file '{vm._ffconcat_escape(c)}'\n" for c in (a, other)), encoding="utf-8")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", joined],
                   check=True)
    assert not vm._stream_copy_frame_exact([a, b], joined)


def add_series(folder, base, mtime):
    """Leave behind the manifest an earlier merge to `base`.mp4 would have written."""
    path = folder / f"{base}.manifest.json"
    path.write_text(json.dumps({"parts": {"1": {"filename": f"{base}_part1.mp4"}}}), encoding="utf-8")
    os.utime(path, (mtime, mtime))


@pytest.fixture(scope="module")
def tk_root():
    # One interpreter for the module: a second Tk() can fail to start on Store Python.
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def window(tk_root, monkeypatch):
    """A real, hidden window whose Run button stops short of starting the engine."""
    import tkinter as tk

    import run_gui

    monkeypatch.setattr(run_gui.RushesGUI, "_worker", lambda self: None)
    top = tk.Toplevel(tk_root)
    top.withdraw()
    yield run_gui.RushesGUI(top)
    top.destroy()


def test_gui_suggests_the_name_the_output_folder_already_uses(window, tmp_path):
    add_series(tmp_path, "merged", 1_000)
    add_series(tmp_path, "Finished videos", 2_000)
    (tmp_path / "broken.manifest.json").write_text("not json", encoding="utf-8")

    window.output_dir.set(str(tmp_path))
    assert window.output_name.get() == "Finished videos.mp4"

    window.output_dir.set(str(tmp_path / "nowhere"))
    assert window.output_name.get() == "merged.mp4"


def test_gui_does_not_overwrite_a_typed_name(window, tmp_path):
    add_series(tmp_path, "Finished videos", 1_000)
    window.output_name.set("holiday.mp4")

    window.output_dir.set(str(tmp_path))

    assert window.output_name.get() == "holiday.mp4"


@pytest.mark.parametrize(
    "answer, runs_as",
    [(True, "Finished videos.mp4"), (False, "merged.mp4"), (None, None)],
)
def test_gui_asks_before_starting_a_second_series(window, tmp_path, monkeypatch, answer, runs_as):
    import run_gui

    add_series(tmp_path, "Finished videos", 1_000)
    window.input_dir.set(str(tmp_path))
    window.output_dir.set(str(tmp_path))
    window.output_name.set("merged.mp4")
    questions = []
    monkeypatch.setattr(run_gui.messagebox, "askyesnocancel", lambda *a, **k: questions.append(a) or answer)

    window._run_merge()

    assert len(questions) == 1
    if runs_as is None:
        assert not window._running
    else:
        assert window._run_out_path == str(tmp_path / runs_as)
        assert window.output_name.get() == runs_as


def test_gui_does_not_ask_when_the_name_continues_a_series(window, tmp_path, monkeypatch):
    import run_gui

    add_series(tmp_path, "Finished videos", 1_000)
    add_series(tmp_path, "merged", 2_000)
    window.input_dir.set(str(tmp_path))
    window.output_dir.set(str(tmp_path))
    window.output_name.set("Finished videos.mp4")
    monkeypatch.setattr(run_gui.messagebox, "askyesnocancel", lambda *a, **k: pytest.fail("asked"))

    window._run_merge()

    assert window._run_out_path == str(tmp_path / "Finished videos.mp4")
