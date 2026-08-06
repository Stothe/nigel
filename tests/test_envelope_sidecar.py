"""Disk persistence for the beak envelope cache (<wav>.env.json sidecars).

The in-memory envelope LRU dies with the process; sidecars are what make
pre-rendered cache audio instant on the first play after an API restart.
"""
import json
import os
import time
import wave

from nigel_api import audio


def _write_wav(path, seconds, sr=16000):
    """A real, readable 16kHz mono int16 WAV of the given duration."""
    n_frames = int(seconds * sr)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n_frames)


class TestEnvelopeSidecar:
    def setup_method(self):
        audio._envelope_cache.clear()

    def test_compute_writes_sidecar_under_persist_root(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NIGEL_ENVELOPE_PERSIST_ROOT", str(tmp_path))
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)

        envelope, duration, rms = audio.compute_envelope(str(wav_path))

        sidecar = tmp_path / "clip.wav.env.json"
        assert sidecar.is_file()
        data = json.loads(sidecar.read_text())
        assert data["v"] == 1
        assert data["mtime_ns"] == os.stat(wav_path).st_mtime_ns
        assert data["duration"] == duration
        assert [tuple(e) for e in data["envelope"]] == [
            (ts, bool(s)) for ts, s in envelope]
        assert data["rms_values"] == rms

    def test_no_sidecar_outside_persist_root(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NIGEL_ENVELOPE_PERSIST_ROOT",
                           str(tmp_path / "elsewhere"))
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)

        audio.compute_envelope(str(wav_path))

        assert not (tmp_path / "clip.wav.env.json").exists()

    def test_sidecar_serves_fresh_process(self, tmp_path, monkeypatch):
        """After the memory LRU is gone, the answer must come from disk.

        Proven by tampering: a sentinel duration written into the sidecar
        comes back from compute_envelope, which is only possible if the
        per-sample pass was skipped in favor of the sidecar.
        """
        monkeypatch.setenv("NIGEL_ENVELOPE_PERSIST_ROOT", str(tmp_path))
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)
        audio.compute_envelope(str(wav_path))

        sidecar = tmp_path / "clip.wav.env.json"
        data = json.loads(sidecar.read_text())
        data["duration"] = 123.456
        sidecar.write_text(json.dumps(data))
        audio._envelope_cache.clear()  # simulate API restart

        _, duration, _ = audio.compute_envelope(str(wav_path))

        assert duration == 123.456

    def test_sidecar_hit_populates_memory_lru(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NIGEL_ENVELOPE_PERSIST_ROOT", str(tmp_path))
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)
        audio.compute_envelope(str(wav_path))
        audio._envelope_cache.clear()

        audio.compute_envelope(str(wav_path))

        assert len(audio._envelope_cache) == 1

    def test_stale_mtime_recomputes_and_rewrites(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NIGEL_ENVELOPE_PERSIST_ROOT", str(tmp_path))
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)
        audio.compute_envelope(str(wav_path))

        sidecar = tmp_path / "clip.wav.env.json"
        data = json.loads(sidecar.read_text())
        data["duration"] = 123.456
        sidecar.write_text(json.dumps(data))

        _write_wav(wav_path, seconds=0.6)
        now_ns = time.time_ns()
        os.utime(wav_path, ns=(now_ns + 10**9, now_ns + 10**9))
        audio._envelope_cache.clear()

        _, duration, _ = audio.compute_envelope(str(wav_path))

        assert duration != 123.456
        fresh = json.loads(sidecar.read_text())
        assert fresh["mtime_ns"] == os.stat(wav_path).st_mtime_ns

    def test_param_mismatch_ignores_sidecar(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NIGEL_ENVELOPE_PERSIST_ROOT", str(tmp_path))
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)
        audio.compute_envelope(str(wav_path), pct=75)

        sidecar = tmp_path / "clip.wav.env.json"
        data = json.loads(sidecar.read_text())
        data["duration"] = 123.456
        sidecar.write_text(json.dumps(data))
        audio._envelope_cache.clear()

        _, duration, _ = audio.compute_envelope(str(wav_path), pct=70)

        assert duration != 123.456

    def test_corrupt_sidecar_is_ignored(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NIGEL_ENVELOPE_PERSIST_ROOT", str(tmp_path))
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)
        (tmp_path / "clip.wav.env.json").write_text("{not json")

        _, duration, rms = audio.compute_envelope(str(wav_path))

        assert duration > 0
        assert rms
