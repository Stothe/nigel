"""End-to-end test of the video pipeline against a synthetic clip.

A real take cannot be tested — it needs the bird and a camera. So this builds a
video with a KNOWN period out of numpy frames, encodes it with ffmpeg, and
requires the pipeline to recover that period through the same decode path a
phone clip takes. This is what makes the tooling trustworthy BEFORE the capture
session rather than after it.
"""

import importlib.util
import json
import shutil
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

import numpy as np
import pytest

CAMPRO = Path(__file__).resolve().parents[1] / "bin" / "campro"

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def load():
    """Import `bin/campro` as a module.

    The explicit SourceFileLoader is required: the file has no `.py` suffix, and
    `spec_from_file_location` infers its loader from the extension — with none
    recognised it returns None rather than raising.
    """
    spec = importlib.util.spec_from_file_location(
        "campro", CAMPRO, loader=SourceFileLoader("campro", str(CAMPRO)))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_clip(path, period_s=8.0, duration_s=32.0, fps=30.0, w=96, h=64):
    """A bright bar sliding up and down once per `period_s`."""
    n = int(duration_s * fps)
    frames = np.zeros((n, h, w), dtype=np.uint8)
    for i in range(n):
        t = i / fps
        centre = int((h / 2) + (h / 3) * np.sin(2 * np.pi * t / period_s))
        frames[i, max(0, centre - 3):centre + 3, 10:w - 10] = 255
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray",
         "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        input=frames.tobytes(), check=True)


class TestSignalExtraction:
    def test_recovers_the_planted_period(self, tmp_path):
        clip = tmp_path / "synth.mp4"
        make_clip(clip, period_s=8.0, duration_s=32.0, fps=30.0)
        mod = load()
        signal, fps = mod.motion_signal(str(clip))
        from nigel_api.camprofile import recover_period
        assert recover_period(signal, fps) == pytest.approx(8.0, abs=0.2)

    def test_signal_length_matches_the_clip(self, tmp_path):
        clip = tmp_path / "synth.mp4"
        make_clip(clip, period_s=8.0, duration_s=16.0, fps=30.0)
        mod = load()
        signal, fps = mod.motion_signal(str(clip))
        assert 0.8 * 16.0 * fps <= len(signal) <= 1.2 * 16.0 * fps


class TestVerdict:
    def test_three_closures_per_revolution(self, tmp_path):
        clip = tmp_path / "synth.mp4"
        make_clip(clip, period_s=8.0, duration_s=32.0, fps=30.0)
        manifest = tmp_path / "take.json"
        manifest.write_text(json.dumps({
            "pwm": 100, "direction": "forward", "run_ms": 32000,
            "usable": True, "overflowed": False,
            "closures_us": [0, 2666000, 5332000, 7998000],
            "intervals_s": [2.666, 2.666, 2.666],
            "edges_per_closure": 2.0, "classification": "uniform",
        }))
        out = tmp_path / "result.json"
        subprocess.run(
            [sys.executable, str(CAMPRO), str(clip), str(manifest),
             "--json", str(out)], check=True, capture_output=True)
        assert json.loads(out.read_text())["verdict"]["k"] == 3

    def test_rejects_an_inverted_period_range(self, tmp_path):
        # Must not be swallowed by the gates' "re-shoot" handler: re-shooting
        # cannot fix a bad argument, and the advice would hide the real mistake.
        clip = tmp_path / "synth.mp4"
        make_clip(clip, period_s=8.0, duration_s=32.0, fps=30.0)
        manifest = tmp_path / "take.json"
        manifest.write_text(json.dumps({
            "pwm": 100, "direction": "forward", "run_ms": 32000,
            "usable": True, "overflowed": False,
            "closures_us": [0, 2666000, 5332000, 7998000],
            "intervals_s": [2.666, 2.666, 2.666],
            "edges_per_closure": 2.0, "classification": "uniform",
        }))
        done = subprocess.run(
            [sys.executable, str(CAMPRO), str(clip), str(manifest),
             "--min-period", "20", "--max-period", "5"],
            capture_output=True, text=True)
        assert done.returncode != 0
        assert "re-shoot" not in (done.stdout + done.stderr).lower()
        assert "min-period" in (done.stdout + done.stderr)

    def test_percentile_is_tunable(self, tmp_path):
        # The knob exists so a small subject can be re-analysed without
        # re-shooting. Both settings must recover the planted period here.
        clip = tmp_path / "synth.mp4"
        make_clip(clip, period_s=8.0, duration_s=32.0, fps=30.0)
        mod = load()
        from nigel_api.camprofile import recover_period
        for pct in (99.0, 99.8):
            signal, fps = mod.motion_signal(str(clip), pct)
            assert recover_period(signal, fps) == pytest.approx(8.0, abs=0.2)

    def test_refuses_a_clip_too_short_to_measure(self, tmp_path):
        # Under two revolutions, `repeatability` raises. That must surface as an
        # instruction to re-shoot, not as a traceback — the person reading it is
        # standing at a tripod deciding whether to film again.
        clip = tmp_path / "short.mp4"
        make_clip(clip, period_s=8.0, duration_s=12.0, fps=30.0)
        manifest = tmp_path / "take.json"
        manifest.write_text(json.dumps({
            "pwm": 100, "direction": "forward", "run_ms": 12000,
            "usable": True, "overflowed": False,
            "closures_us": [0, 2666000, 5332000, 7998000],
            "intervals_s": [2.666, 2.666, 2.666],
            "edges_per_closure": 2.0, "classification": "uniform",
        }))
        done = subprocess.run(
            [sys.executable, str(CAMPRO), str(clip), str(manifest)],
            capture_output=True, text=True)
        assert done.returncode != 0
        assert "Traceback" not in done.stderr
        assert "re-shoot" in (done.stdout + done.stderr).lower()

    def test_refuses_an_overflowed_manifest(self, tmp_path):
        clip = tmp_path / "synth.mp4"
        make_clip(clip, period_s=8.0, duration_s=32.0, fps=30.0)
        manifest = tmp_path / "take.json"
        manifest.write_text(json.dumps({
            "pwm": 100, "direction": "forward", "run_ms": 32000,
            "usable": False, "overflowed": True,
            "closures_us": [0, 2666000], "intervals_s": [2.666],
            "edges_per_closure": 2.0, "classification": "insufficient",
        }))
        done = subprocess.run(
            [sys.executable, str(CAMPRO), str(clip), str(manifest)],
            capture_output=True, text=True)
        assert done.returncode != 0
        assert "overflow" in (done.stdout + done.stderr).lower()

    def test_refuses_a_dry_run_manifest(self, tmp_path):
        # camtrace --dry-run writes a synthetic 3-closure trace. Against a real
        # clip it scores a confident k=3 — the maximally consequential wrong
        # answer, reachable just by checking the plumbing first.
        clip = tmp_path / "synth.mp4"
        make_clip(clip, period_s=8.0, duration_s=32.0, fps=30.0)
        manifest = tmp_path / "take.json"
        manifest.write_text(json.dumps({
            "pwm": 100, "direction": "forward", "run_ms": 32000,
            "usable": True, "overflowed": False, "dry_run": True,
            "closures_us": [0, 2700000, 5400000],
            "intervals_s": [2.7, 2.7],
            "edges_per_closure": 2.0, "classification": "uniform",
        }))
        done = subprocess.run(
            [sys.executable, str(CAMPRO), str(clip), str(manifest)],
            capture_output=True, text=True)
        assert done.returncode != 0
        assert "dry-run" in (done.stdout + done.stderr).lower()
