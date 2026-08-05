"""Tests for playback serialization.

Every sound Nigel makes now goes through play_wav — CLI speech included, via
beakplay posting to /nigel/audio/play. The ESP32 accepts one client at a time
and _play_wav_inner holds a persistent socket for a whole utterance, so
overlapping calls have to queue rather than interleave.

Queueing alone is not enough, though: the stalling loop in ask-bird is built to
be cut off mid-sentence. Killing the shell that asked for a sound no longer
stops it, so stop_playback() has to drain what is waiting as well as kill what
is playing — otherwise cancelling a stall would still let every queued filler
out in front of the real answer.
"""

import asyncio
import os

import pytest

from nigel_api import audio
from nigel_api.config import NigelConfig


class FakeEsp:
    def __init__(self):
        self.cmds = []

    async def send_cmd(self, cmd):
        self.cmds.append(cmd)
        return "OK: fake"


@pytest.fixture
def wav(tmp_path):
    """play_wav only stats the path before handing off to the patched inner."""
    p = tmp_path / "clip.wav"
    p.write_bytes(b"RIFF")
    return str(p)


def _record_overlap(monkeypatch, hold=0.05):
    """Patch _play_wav_inner to log enter/exit around a delay."""
    events = []

    async def fake_inner(esp32, wav_path, *args, **kwargs):
        events.append(("enter", os.path.basename(wav_path)))
        await asyncio.sleep(hold)
        events.append(("exit", os.path.basename(wav_path)))

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)
    return events


def test_concurrent_playback_serializes(monkeypatch, tmp_path):
    """Two sounds started together play one after the other, never overlapping."""
    first = tmp_path / "a.wav"
    second = tmp_path / "b.wav"
    for p in (first, second):
        p.write_bytes(b"RIFF")
    events = _record_overlap(monkeypatch)

    async def run():
        esp = FakeEsp()
        await asyncio.gather(
            audio.play_wav(esp, str(first)),
            audio.play_wav(esp, str(second)),
        )

    asyncio.run(run())

    # Strict alternation is the assertion that matters: an "enter" immediately
    # after another "enter" would mean two sounds sharing the ESP32 socket.
    assert [kind for kind, _ in events] == ["enter", "exit", "enter", "exit"]


def test_queued_playback_runs_in_order(monkeypatch, tmp_path):
    """The queue is FIFO — sounds come out in the order they were requested."""
    paths = []
    for name in ("one.wav", "two.wav", "three.wav"):
        p = tmp_path / name
        p.write_bytes(b"RIFF")
        paths.append(str(p))
    events = _record_overlap(monkeypatch, hold=0.01)

    async def run():
        esp = FakeEsp()
        tasks = []
        for p in paths:
            tasks.append(asyncio.create_task(audio.play_wav(esp, p)))
            await asyncio.sleep(0.005)   # establish request order
        await asyncio.gather(*tasks)

    asyncio.run(run())

    played = [name for kind, name in events if kind == "enter"]
    assert played == ["one.wav", "two.wav", "three.wav"]


def test_stop_drains_queued_playback(monkeypatch, wav):
    """A stop cancels what is queued, not just what is playing.

    This is what makes ask-bird's stall loop interruptible: without it, killing
    the loop leaves its already-requested fillers to play out ahead of the
    answer.
    """
    started = []

    async def fake_inner(esp32, wav_path, *args, **kwargs):
        started.append(wav_path)
        await asyncio.sleep(0.1)

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)

    async def run():
        esp = FakeEsp()
        playing = asyncio.create_task(audio.play_wav(esp, wav))
        await asyncio.sleep(0.01)            # let it take the lock
        queued = asyncio.create_task(audio.play_wav(esp, wav))
        await asyncio.sleep(0.01)            # let it get in line
        await audio.stop_playback(esp)
        await asyncio.gather(playing, queued)

    asyncio.run(run())

    assert len(started) == 1, "the queued sound played despite the stop"


def test_drain_drops_queued_but_lets_playing_finish(monkeypatch, wav):
    """The answer path's polite version of stop.

    stop_playback() chops the in-flight clip mid-word — audible as Nigel
    cutting himself off the instant the LLM returns. drain_pending() drops
    what is waiting in line (the stall loop's remaining fillers) while the
    clip already out of the beak plays to its natural end; the answer then
    queues behind it.
    """
    events = _record_overlap(monkeypatch, hold=0.05)

    async def run():
        esp = FakeEsp()
        playing = asyncio.create_task(audio.play_wav(esp, wav))
        await asyncio.sleep(0.01)            # let it take the lock
        queued = asyncio.create_task(audio.play_wav(esp, wav))
        await asyncio.sleep(0.01)            # let it get in line
        audio.drain_pending()
        await asyncio.gather(playing, queued)

    asyncio.run(run())

    assert [kind for kind, _ in events] == ["enter", "exit"], \
        "drain must neither cut the playing sound nor admit the queued one"


def test_playback_after_drain_still_works(monkeypatch, wav):
    """A drain drops the line that exists NOW, not sounds requested after."""
    started = []

    async def fake_inner(esp32, wav_path, *args, **kwargs):
        started.append(wav_path)

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)

    async def run():
        audio.drain_pending()
        await audio.play_wav(FakeEsp(), wav)

    asyncio.run(run())

    assert started == [wav]


def test_playback_after_stop_still_works(monkeypatch, wav):
    """A stop drains the queue but does not wedge the lock for later callers."""
    started = []

    async def fake_inner(esp32, wav_path, *args, **kwargs):
        started.append(wav_path)
        await asyncio.sleep(0.01)

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)

    async def run():
        esp = FakeEsp()
        await audio.stop_playback(esp)
        await audio.play_wav(esp, wav)

    asyncio.run(run())

    assert started == [wav]


def test_stop_playback_bumps_generation(monkeypatch, wav):
    """The drain is generation-based, so every stop must move the counter."""

    async def run():
        esp = FakeEsp()
        before = audio._playback_generation
        await audio.stop_playback(esp)
        assert audio._playback_generation > before

    asyncio.run(run())


def test_playback_generation_reflects_stops():
    initial = audio.playback_generation()
    audio._playback_generation += 1
    assert audio.playback_generation() == initial + 1


def test_unset_beak_params_come_from_config(monkeypatch, wav):
    """A caller that omits beak params gets nigel.conf, not stale defaults.

    play_wav used to carry hardcoded defaults (threshold_pct=75, beak_pwm=255),
    so a caller passing only beak_offset silently ran on them. That is what put
    the chatty auto-mode routines and the annoying-mode squawks on a threshold
    of 75 while the tuned value was 70 — the right code path with the wrong
    settings, which is indistinguishable from bad sync.
    """
    seen = {}

    async def fake_inner(esp32, wav_path, beak_offset, quick, threshold_pct,
                         beak_pwm, cfg, min_gap_ms_override=None):
        seen.update(beak_offset=beak_offset, threshold_pct=threshold_pct,
                    beak_pwm=beak_pwm)

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)

    class FakeConfig:
        beak_offset = 0.05
        beak_threshold_pct = 70
        beak_pwm = 240

    monkeypatch.setattr(audio, "read_nigel_conf", lambda: FakeConfig())

    async def run():
        await audio.play_wav(FakeEsp(), wav)

    asyncio.run(run())

    assert seen == {"beak_offset": 0.05, "threshold_pct": 70, "beak_pwm": 240}


def test_explicit_beak_params_still_win(monkeypatch, wav):
    """Config resolution must not override a caller that asked for something.

    The beak-test endpoint sweeps values deliberately; config filling in over
    the top would make it untunable.
    """
    seen = {}

    async def fake_inner(esp32, wav_path, beak_offset, quick, threshold_pct,
                         beak_pwm, cfg, min_gap_ms_override=None):
        seen.update(beak_offset=beak_offset, threshold_pct=threshold_pct,
                    beak_pwm=beak_pwm)

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)

    class FakeConfig:
        beak_offset = 0.05
        beak_threshold_pct = 70
        beak_pwm = 240

    monkeypatch.setattr(audio, "read_nigel_conf", lambda: FakeConfig())

    async def run():
        await audio.play_wav(FakeEsp(), wav, beak_offset=-0.3,
                             threshold_pct=90, beak_pwm=120)

    asyncio.run(run())

    assert seen == {"beak_offset": -0.3, "threshold_pct": 90, "beak_pwm": 120}


def test_min_gap_ms_override_reaches_inner(monkeypatch, wav):
    """A caller-supplied min_gap_ms must reach _play_wav_inner untouched.

    Unlike beak_offset/threshold_pct/beak_pwm, min_gap_ms has no config
    fallback resolved in play_wav itself — None is passed straight through,
    and _play_wav_inner falls back to nigel.conf's beak_min_gap_ms only then.
    """
    seen = {}

    async def fake_inner(esp32, wav_path, beak_offset, quick, threshold_pct,
                         beak_pwm, cfg, min_gap_ms_override=None):
        seen["min_gap_ms_override"] = min_gap_ms_override

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)

    class FakeConfig:
        beak_offset = 0.05
        beak_threshold_pct = 70
        beak_pwm = 240

    monkeypatch.setattr(audio, "read_nigel_conf", lambda: FakeConfig())

    async def run():
        await audio.play_wav(FakeEsp(), wav, min_gap_ms=400)

    asyncio.run(run())

    assert seen["min_gap_ms_override"] == 400


def test_missing_file_raises_without_taking_the_lock(monkeypatch, wav):
    """A bad path must not leave the lock held — that would mute the bird."""
    started = []

    async def fake_inner(esp32, wav_path, *args, **kwargs):
        started.append(wav_path)

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)

    async def run():
        esp = FakeEsp()
        with pytest.raises(FileNotFoundError):
            await audio.play_wav(esp, "/nonexistent/nope.wav")
        # If the failed call had held the lock, this would hang.
        await asyncio.wait_for(audio.play_wav(esp, wav), timeout=2)

    asyncio.run(run())

    assert started == [wav]


def test_config_resolved_once_and_threaded_through(monkeypatch, wav):
    """play_wav must resolve nigel.conf once and pass it to _play_wav_inner,
    not leave the inner function to re-read it.

    Regression: _play_wav_inner used to call read_nigel_conf() again itself
    (once for the volume in the beak-sync-off branch, once more for the
    smoothing config), so a single playback parsed the conf file 2-3 times.
    """
    real_cfg = NigelConfig()
    calls = {"n": 0}

    def counting_read():
        calls["n"] += 1
        return real_cfg

    monkeypatch.setattr(audio, "read_nigel_conf", counting_read)

    seen = {}

    async def fake_inner(esp32, wav_path, beak_offset, quick, threshold_pct,
                         beak_pwm, cfg, min_gap_ms_override=None):
        seen["cfg"] = cfg

    monkeypatch.setattr(audio, "_play_wav_inner", fake_inner)

    async def run():
        await audio.play_wav(FakeEsp(), wav)

    asyncio.run(run())

    assert calls["n"] == 1, "nigel.conf should be read exactly once per playback"
    assert seen["cfg"] is real_cfg, "the same cfg object must reach _play_wav_inner"


class TestBeakSyncDisabledPlayerArgs:
    """The NIGEL_BEAK_SYNC=0 path: no ESP32 commands, just spawn the player.

    Regression (audit 8a): for paplay, -v means --verbose (no argument), not
    afplay's -v <volume>. Passing "-v <volume> <wav>" to paplay hands it two
    positional FILE args instead, which it rejects into DEVNULL -- total
    silence on Linux whenever beak sync is disabled.
    """

    class FakeConfig:
        audio_volume = 0.42

    def _capture_exec_args(self, monkeypatch):
        # Never let a dev Mac with NIGEL_AUDIO_DEVICE set in its environment
        # actually drive real SwitchAudioSource output routing during a test.
        monkeypatch.setattr(audio, "NIGEL_AUDIO_DEVICE", "")

        captured = {}

        async def fake_exec(*args, **kwargs):
            captured["args"] = args

            class FakeProc:
                async def wait(self_inner):
                    return 0

            return FakeProc()

        monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", fake_exec)
        return captured

    def test_paplay_does_not_receive_dash_v(self, monkeypatch, wav):
        monkeypatch.setattr(audio, "_beak_sync_enabled", lambda: False)
        monkeypatch.setattr(audio, "AUDIO_PLAYER", "paplay")
        captured = self._capture_exec_args(monkeypatch)

        asyncio.run(audio._play_wav_inner(
            FakeEsp(), wav, beak_offset=0.0, quick=False, threshold_pct=75,
            beak_pwm=255, cfg=self.FakeConfig()))

        assert captured["args"] == ("paplay", wav), captured["args"]

    def test_afplay_still_gets_dash_v(self, monkeypatch, wav):
        monkeypatch.setattr(audio, "_beak_sync_enabled", lambda: False)
        monkeypatch.setattr(audio, "AUDIO_PLAYER", "afplay")
        captured = self._capture_exec_args(monkeypatch)

        asyncio.run(audio._play_wav_inner(
            FakeEsp(), wav, beak_offset=0.0, quick=False, threshold_pct=75,
            beak_pwm=255, cfg=self.FakeConfig()))

        assert captured["args"] == ("afplay", "-v", "0.42", wav), captured["args"]
