"""Tests for bin/nigel_wake.py (sherpa-onnx wake word listener)."""
import importlib.util
import json
import subprocess
import types
import wave
from pathlib import Path
import threading
import time

import numpy as np
import pytest

WAKE_PATH = Path(__file__).resolve().parents[1] / "bin" / "nigel_wake.py"


def load_wake():
    spec = importlib.util.spec_from_file_location("nigel_wake", WAKE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def wake():
    return load_wake()


def _write_silence_wav(path, seconds, sr=16000):
    """A real, readable 16kHz mono int16 WAV of the given duration."""
    n_frames = int(seconds * sr)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n_frames)


class TestFrameSlicer:
    def test_exact_frame_passes_through(self, wake):
        s = wake.FrameSlicer(4)
        assert s.feed(b"abcd") == [b"abcd"]

    def test_accumulates_across_feeds(self, wake):
        s = wake.FrameSlicer(4)
        assert s.feed(b"ab") == []
        assert s.feed(b"cd") == [b"abcd"]

    def test_multiple_frames_per_feed_with_remainder(self, wake):
        s = wake.FrameSlicer(4)
        assert s.feed(b"abcdefghij") == [b"abcd", b"efgh"]
        assert s.feed(b"kl") == [b"ijkl"]

    def test_flush_drops_partial(self, wake):
        s = wake.FrameSlicer(4)
        s.feed(b"abc")
        s.flush()
        assert s.feed(b"defg") == [b"defg"]

    def test_import_has_no_side_effects(self):
        # Import must not exit, spawn processes, or need keys (old version
        # sys.exit'd at import without a Deepgram key).
        mod = load_wake()
        assert hasattr(mod, "FrameSlicer")


class TestSpeechGate:
    def test_caches_within_ttl(self, wake):
        calls = []
        clock = [0.0]
        gate = wake.SpeechGate(
            ttl=0.2, now=lambda: clock[0],
            fetch=lambda: calls.append(1) or True)
        assert gate.speaking() is True
        assert gate.speaking() is True          # within ttl -> no refetch
        assert len(calls) == 1
        clock[0] = 0.3
        gate.speaking()                          # ttl expired -> refetch
        assert len(calls) == 2

    def test_fail_open_on_fetch_error(self, wake):
        def boom():
            raise OSError("api down")
        gate = wake.SpeechGate(ttl=0, now=lambda: 0, fetch=boom)
        assert gate.speaking() is False

    def test_poll_transition_fires_on_true_to_false(self, wake):
        vals = iter([True, True, False, False])
        clock = [0.0]

        def tick():
            clock[0] += 1.0
            return next(vals)

        gate = wake.SpeechGate(ttl=0, now=lambda: clock[0], fetch=tick)
        assert gate.poll_transition() is False   # False->True: no flush
        assert gate.poll_transition() is False   # still True
        assert gate.poll_transition() is True    # True->False: flush now
        assert gate.poll_transition() is False   # stays quiet


import io


class FakeArecord:
    """Stands in for the arecord Popen: serves fixed chunks then EOF."""

    def __init__(self, chunks):
        self.stdout = io.BytesIO(b"".join(chunks))
        self.terminated = False

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


class BlockingFakeArecord:
    """Fake arecord that blocks on read() until terminate() is called.

    This simulates real blocking I/O on a pipe. Used to catch deadlock bugs
    where the lock is held during the blocking read().
    """

    def __init__(self):
        self.read_event = threading.Event()
        self.terminated = False

    def terminate(self):
        self.terminated = True
        self.read_event.set()

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True
        self.read_event.set()

    @property
    def stdout(self):
        return self

    def read(self, nbytes):
        # Block until terminate() is called (sets read_event)
        self.read_event.wait()
        # Return empty to signal EOF once unblocked
        return b""


class TestMicStream:
    def test_reads_chunks_in_order(self, wake):
        fake = FakeArecord([b"aa" * 2048])
        stream = wake.MicStream(popen_factory=lambda: fake, sleep=lambda s: None)
        stream.start()
        got = stream.read(timeout=2)
        assert got and got.startswith(b"aa")
        stream.stop()

    def test_restarts_on_eof_with_backoff(self, wake):
        made = []

        def factory():
            # Only the very first process yields a chunk before EOF; every
            # respawn hits EOF immediately. A successful chunk read resets
            # backoff to backoff_start (see _reader), so if respawns also
            # produced data the backoff would never be observed doubling —
            # this is what made the old assertion's "or naps[0] == 1.0"
            # escape hatch necessary. With EOF-only respawns, consecutive
            # EOFs are guaranteed and the doubling is deterministic.
            if not made:
                made.append(FakeArecord([b"x" * 4096]))
            else:
                made.append(FakeArecord([]))
            return made[-1]

        naps = []
        stream = wake.MicStream(
            popen_factory=factory, backoff_start=1.0, backoff_max=4.0,
            sleep=naps.append)
        stream.start()
        deadline = time.time() + 2
        while stream.restarts < 3 and time.time() < deadline:
            stream.read(timeout=0.05)
        stream.stop()
        assert stream.restarts >= 3
        assert naps[:3] == [1.0, 2.0, 4.0]

    def test_flush_empties_queue(self, wake):
        fake = FakeArecord([b"y" * 4096] * 3)
        stream = wake.MicStream(popen_factory=lambda: fake, sleep=lambda s: None)
        stream.start()
        assert stream.read(timeout=2)            # wait until reader ran
        stream.flush()
        stream.stop()
        assert stream.read(timeout=0.05) is None

    def test_stop_terminates_all_respawned_procs(self, wake):
        """Verify stop() terminates all processes, including respawned ones.

        Pins the race condition where:
        1. Reader gets EOF, checks _stop (False), starts backoff sleep
        2. Main thread calls stop(), sets _stop, terminates OLD proc
        3. Reader wakes, respawns NEW proc into self._proc
        4. stop() has already read and terminated the old ref, never sees new proc

        Without proper locking, the new proc is orphaned.
        """
        made = []

        def factory():
            made.append(FakeArecord([b"x" * 4096]))
            return made[-1]

        stream = wake.MicStream(
            popen_factory=factory,
            backoff_start=0.001,
            backoff_max=0.001,
            sleep=lambda s: None  # No delay; let reader respawn quickly
        )

        stream.start()

        # Trigger several reads to cause respawns
        deadline = time.time() + 1
        while len(made) < 3 and time.time() < deadline:
            stream.read(timeout=0.01)

        # Now stop — must catch all processes, including any respawned during join
        stream.stop()

        # ALL processes must be terminated
        assert len(made) > 0, "No processes created"
        for i, proc in enumerate(made):
            assert proc.terminated, f"Process {i} ({id(proc)}) was not terminated"

    def test_stop_does_not_deadlock_on_blocking_read(self, wake):
        """Verify stop() doesn't deadlock when reader is blocked in read().

        If the lock is held during the blocking read(), stop() will deadlock:
        - Reader holds lock while blocked in read()
        - stop() tries to acquire lock to terminate proc
        - terminate() unblocks read(), but stop() can't call it (waiting for lock)
        - DEADLOCK

        This test uses BlockingFakeArecord to simulate real blocking I/O.
        """
        fake = BlockingFakeArecord()
        stream = wake.MicStream(popen_factory=lambda: fake, sleep=lambda s: None)
        stream.start()

        # Wait to ensure reader is blocked in read()
        time.sleep(0.1)

        # stop() should complete quickly, not hang
        start = time.time()
        stream.stop()
        elapsed = time.time() - start

        # If deadlocked, this would hang for 3+ seconds (thread join timeout)
        # Give a 2 second grace period for slow systems
        assert elapsed < 2.0, f"stop() took {elapsed:.2f}s; likely deadlocked"
        assert fake.terminated, "Process not terminated"


class TestEnsureAwake:
    def test_idle_switches_to_awake(self, wake, monkeypatch):
        posts = []
        monkeypatch.setattr(wake, "api_get_json", lambda p: {"mode": "idle"})
        monkeypatch.setattr(
            wake, "api_post",
            lambda p, timeout=10: posts.append((p, timeout)) or True)
        wake.ensure_awake()
        # A hung mode API must not stall pre-capture as long as api_post's
        # 10s default — this call is hardened down to 3s.
        assert posts == [("/nigel/mode?mode=awake", 3)]

    def test_awake_makes_no_mode_call(self, wake, monkeypatch):
        posts = []
        monkeypatch.setattr(wake, "api_get_json", lambda p: {"mode": "awake"})
        monkeypatch.setattr(
            wake, "api_post",
            lambda p, timeout=10: posts.append((p, timeout)) or True)
        wake.ensure_awake()
        assert posts == []

    def test_api_error_is_survivable(self, wake, monkeypatch):
        monkeypatch.setattr(wake, "api_get_json", lambda p: None)
        wake.ensure_awake()          # must not raise


class TestHandleWake:
    def test_orchestration_order_and_flush(self, wake, monkeypatch):
        """No sound before capture; cue up first, chirp only after capture."""
        events = []
        monkeypatch.setattr(wake, "start_listening_cue",
                            lambda: events.append("cue"))
        monkeypatch.setattr(wake, "play_chirp", lambda: events.append("chirp"))
        monkeypatch.setattr(wake, "ensure_awake", lambda: events.append("mode"))
        monkeypatch.setattr(wake, "transcribe_stream",
                            lambda s, k: events.append("stt") or "mai tai?")
        monkeypatch.setattr(wake, "dispatch_ask_bird",
                            lambda t: events.append(f"ask:{t}"))

        class S:
            def flush(self):
                events.append("flush")

        wake.handle_wake(S(), "dgkey")
        assert events == ["cue", "mode", "stt", "ask:mai tai?", "flush"]
        assert "chirp" not in events, \
            "an ack chirp on success steps on cache-hit answers (~0.4s)"

    def test_empty_transcript_skips_ask_bird(self, wake, monkeypatch):
        events = []
        monkeypatch.setattr(wake, "start_listening_cue", lambda: None)
        monkeypatch.setattr(wake, "play_chirp", lambda: None)
        monkeypatch.setattr(wake, "ensure_awake", lambda: None)
        monkeypatch.setattr(wake, "transcribe_stream", lambda s, k: None)
        monkeypatch.setattr(wake, "dispatch_ask_bird",
                            lambda t: events.append("ask"))

        class S:
            def flush(self):
                events.append("flush")

        wake.handle_wake(S(), "dgkey")
        assert events == ["flush"]

    def test_empty_transcript_still_chirps_once(self, wake, monkeypatch):
        """Heard the wake but not the query -> the post-capture chirp still
        plays, once, as a "huh?"."""
        events = []
        monkeypatch.setattr(wake, "start_listening_cue",
                            lambda: events.append("cue"))
        monkeypatch.setattr(wake, "play_chirp",
                            lambda: events.append("chirp"))
        monkeypatch.setattr(wake, "ensure_awake", lambda: None)
        monkeypatch.setattr(wake, "transcribe_stream", lambda s, k: None)
        monkeypatch.setattr(wake, "dispatch_ask_bird", lambda t: None)

        class S:
            def flush(self):
                pass

        wake.handle_wake(S(), "dgkey")
        assert events.count("chirp") == 1
        assert events.count("cue") == 1


class FakeDetector:
    """process() returns detection on chosen calls."""

    def __init__(self, hits=()):
        self.hits = set(hits)
        self.calls = 0

    def process(self, pcm):
        self.calls += 1
        return 0 if self.calls in self.hits else -1


class FakeGate:
    def __init__(self, speaking=False):
        self._speaking = speaking
        self.transitions = []

    def speaking(self):
        return self._speaking

    def poll_transition(self):
        return False


class TestDetectionLoop:
    def _stream(self, wake, chunks):
        class S:
            def __init__(self):
                self.data = list(chunks)
                self.flushes = 0

            def read(self, timeout=1.0):
                return self.data.pop(0) if self.data else None

            def flush(self):
                self.flushes += 1
        return S()

    def test_detection_fires_on_wake(self, wake):
        stream = self._stream(wake, [b"\x00" * wake.DETECT_FRAME_BYTES])
        porc = FakeDetector(hits={1})
        fired = []
        wake.detection_loop(stream, porc, FakeGate(), lambda: fired.append(1),
                            running=lambda: bool(stream.data) or not fired)
        assert fired == [1]
        assert stream.flushes >= 1        # buffer cleared after wake

    def test_detection_suppressed_while_speaking(self, wake):
        stream = self._stream(wake, [b"\x00" * wake.DETECT_FRAME_BYTES])
        porc = FakeDetector(hits={1})
        fired = []
        wake.detection_loop(stream, porc, FakeGate(speaking=True),
                            lambda: fired.append(1),
                            running=lambda: bool(stream.data))
        assert fired == []

    def test_tap_rotates_at_cap_keeping_recent_audio(self, wake, monkeypatch,
                                                     tmp_path):
        """The debug tap is a ring: at the cap it rotates to .old and
        restarts, so an unattended tap holds the most recent audio."""
        tap = tmp_path / "tap.raw"
        monkeypatch.setenv("NIGEL_WAKE_TAP", str(tap))
        monkeypatch.setenv("NIGEL_WAKE_TAP_MAX_MB", "0.00001")  # ~10 bytes
        stream = self._stream(
            wake, [b"\x00" * wake.DETECT_FRAME_BYTES] * 3)
        wake.detection_loop(stream, FakeDetector(), FakeGate(), lambda: None,
                            running=lambda: bool(stream.data))
        assert (tmp_path / "tap.raw.old").exists()
        assert tap.exists()
        assert tap.stat().st_size <= wake.DETECT_FRAME_BYTES

    def test_bad_tap_cap_env_never_kills_listening(self, wake, monkeypatch,
                                                   tmp_path):
        """A malformed NIGEL_WAKE_TAP_MAX_MB (blank, whitespace from a
        systemd drop-in) must not crash the loop — tap on or off."""
        for tap_on in (False, True):
            if tap_on:
                monkeypatch.setenv("NIGEL_WAKE_TAP", str(tmp_path / "t.raw"))
            else:
                monkeypatch.delenv("NIGEL_WAKE_TAP", raising=False)
            monkeypatch.setenv("NIGEL_WAKE_TAP_MAX_MB", " ")
            stream = self._stream(wake, [b"\x00" * wake.DETECT_FRAME_BYTES])
            wake.detection_loop(stream, FakeDetector(), FakeGate(),
                                lambda: None,
                                running=lambda: bool(stream.data))

    def test_short_reads_accumulate_to_frames(self, wake):
        half = wake.DETECT_FRAME_BYTES // 2
        stream = self._stream(wake, [b"\x00" * half, b"\x00" * half])
        porc = FakeDetector()
        wake.detection_loop(stream, porc, FakeGate(), lambda: None,
                            running=lambda: bool(stream.data))
        assert porc.calls == 1            # two half-chunks -> one frame

    def test_flush_on_speech_transition(self, wake):
        """Verify flush-on-transition: gate.poll_transition()=True triggers flush."""
        class TransitionGate:
            def __init__(self):
                self.poll_count = 0
                self.speaking_val = False

            def speaking(self):
                return self.speaking_val

            def poll_transition(self):
                self.poll_count += 1
                return self.poll_count == 1  # True only on first call

        stream = self._stream(wake, [b"\x00" * wake.DETECT_FRAME_BYTES])
        gate = TransitionGate()
        porc = FakeDetector()
        wake.detection_loop(stream, porc, gate, lambda: None,
                            running=lambda: bool(stream.data))
        # First iteration: poll_transition() returns True, triggers flush
        assert stream.flushes >= 1, "Flush on transition not called"


class FakeSherpaStream:
    """Stands in for the sherpa_onnx per-utterance stream object."""

    def __init__(self):
        self.accept_calls = []

    def accept_waveform(self, sample_rate, samples):
        self.accept_calls.append((sample_rate, np.array(samples)))


class FakeSherpaSpotter:
    """Stands in for sherpa_onnx.KeywordSpotter.

    `results` queues what get_result() returns per call — non-empty means a
    keyword fired. reset_calls counts reset_stream() invocations so tests can
    assert a detection is always followed by a reset (required so one
    utterance can't double-fire).

    is_ready returns True exactly once when there's a detection pending,
    ensuring the drain body gets covered by tests.
    """

    def __init__(self, results=()):
        self._results = list(results)
        self.reset_calls = 0
        self.stream = FakeSherpaStream()
        self._is_ready_call_count = 0

    def create_stream(self):
        return self.stream

    def is_ready(self, stream):
        # Return True exactly once if there's a detection waiting
        if self._results:
            self._is_ready_call_count += 1
            return self._is_ready_call_count == 1
        return False

    def decode_stream(self, stream):
        pass

    def get_result(self, stream):
        return self._results.pop(0) if self._results else ""

    def reset_stream(self, stream):
        self.reset_calls += 1


class TestSherpaDetector:
    def test_process_returns_minus_one_with_no_result(self, wake):
        fake = FakeSherpaSpotter(results=[""])
        det = wake.SherpaDetector(spotter_factory=lambda: fake)
        pcm = np.array([0, 100, -100], dtype=np.int16)
        assert det.process(pcm) == -1
        assert fake.reset_calls == 0

    def test_detection_returns_zero_and_resets_stream(self, wake):
        fake = FakeSherpaSpotter(results=["hey nigel", ""])
        det = wake.SherpaDetector(spotter_factory=lambda: fake)
        pcm = np.array([16384, -16384], dtype=np.int16)

        assert det.process(pcm) == 0
        assert fake.reset_calls == 1
        # one utterance can't double-fire: next call (empty result) is -1
        assert det.process(pcm) == -1
        assert fake.reset_calls == 1

    def test_accept_waveform_uses_sample_rate_and_float_scaling(self, wake):
        fake = FakeSherpaSpotter(results=[""])
        det = wake.SherpaDetector(spotter_factory=lambda: fake)
        pcm = np.array([16384, -16384, 0], dtype=np.int16)

        det.process(pcm)

        assert len(fake.stream.accept_calls) == 1
        sample_rate, samples = fake.stream.accept_calls[0]
        assert sample_rate == wake.SR
        np.testing.assert_allclose(samples, [0.5, -0.5, 0.0])

    def test_delete_is_a_noop(self, wake):
        """Present for contract parity with the old detector; must not raise."""
        fake = FakeSherpaSpotter()
        det = wake.SherpaDetector(spotter_factory=lambda: fake)
        det.delete()


class TestMain:
    """Tests for main() startup validation."""

    MODEL_FILES = ("encoder.onnx", "decoder.onnx", "joiner.onnx",
                   "tokens.txt", "keywords.txt")

    def _make_model_dir(self, tmp_path, missing=None):
        for fname in self.MODEL_FILES:
            if fname == missing:
                continue
            (tmp_path / fname).write_bytes(b"fake")
        return tmp_path

    def test_main_exits_sherpa_not_installed(self, wake, monkeypatch):
        """sherpa_onnx=None exits with clear message."""
        monkeypatch.setattr(wake, "sherpa_onnx", None)
        with pytest.raises(SystemExit) as excinfo:
            wake.main([])
        assert "sherpa" in str(excinfo.value).lower()

    def test_main_exits_model_file_missing(self, wake, monkeypatch, tmp_path):
        """Missing model file exits, naming the specific missing file."""
        monkeypatch.setattr(wake, "sherpa_onnx", object())
        self._make_model_dir(tmp_path, missing="encoder.onnx")
        monkeypatch.setattr(wake, "SHERPA_KWS_DIR", str(tmp_path))
        with pytest.raises(SystemExit) as excinfo:
            wake.main([])
        assert "encoder.onnx" in str(excinfo.value)

    def test_main_exits_no_deepgram_key_without_detect_only(self, wake, monkeypatch, tmp_path):
        """Deepgram key required unless --detect-only."""
        monkeypatch.setattr(wake, "sherpa_onnx", object())
        self._make_model_dir(tmp_path)
        monkeypatch.setattr(wake, "SHERPA_KWS_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_load_env_key", lambda *names: None)
        with pytest.raises(SystemExit) as excinfo:
            wake.main([])  # No --detect-only flag
        assert "deepgram" in str(excinfo.value).lower()

    def test_main_skips_deepgram_check_with_detect_only(self, wake, monkeypatch, tmp_path):
        """With --detect-only, Deepgram key check is skipped."""
        monkeypatch.setattr(wake, "sherpa_onnx", object())
        self._make_model_dir(tmp_path)
        monkeypatch.setattr(wake, "SHERPA_KWS_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_load_env_key", lambda *names: None)

        # Create complete mock objects that satisfy the main() flow
        class FakeStream:
            def start(self):
                pass
            def stop(self):
                pass
            def flush(self):
                pass
        class FakeDetector:
            def delete(self):
                pass
        monkeypatch.setattr(wake, "SherpaDetector",
                            lambda *a, **k: FakeDetector())
        monkeypatch.setattr(wake, "MicStream", FakeStream)
        monkeypatch.setattr(wake, "SpeechGate", object)
        # Mock signal.signal to prevent actual signal handler installation
        monkeypatch.setattr(wake.signal, "signal", lambda *a: None)
        # Intercept detection_loop call to avoid blocking
        detection_loop_called = []
        def mock_detection_loop(*args, **kwargs):
            detection_loop_called.append((args, kwargs))
            # Don't call original to avoid blocking
        monkeypatch.setattr(wake, "detection_loop", mock_detection_loop)
        # Should not raise SystemExit due to missing Deepgram key
        wake.main(["--detect-only"])
        # Verify that the --detect-only mode was used (would raise SystemExit without it)
        assert detection_loop_called

    def test_cleanup_terminates_child_before_stopping_stream(
            self, wake, monkeypatch, tmp_path):
        """SIGTERM/SIGINT cleanup must reap any in-flight ask-bird child —
        otherwise it's orphaned and keeps playing audio through the API
        after nigel-wake restarts."""
        monkeypatch.setattr(wake, "sherpa_onnx", object())
        self._make_model_dir(tmp_path)
        monkeypatch.setattr(wake, "SHERPA_KWS_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_load_env_key", lambda *names: "dgkey")

        events = []

        class FakeStream:
            def start(self):
                pass

            def stop(self):
                events.append("stream_stop")

            def flush(self):
                pass

        class FakeDetector:
            def delete(self):
                events.append("detector_delete")

        monkeypatch.setattr(wake, "SherpaDetector",
                            lambda *a, **k: FakeDetector())
        monkeypatch.setattr(wake, "MicStream", FakeStream)
        monkeypatch.setattr(wake, "SpeechGate", object)
        monkeypatch.setattr(
            wake.AnswerWorker, "terminate_child",
            lambda self: events.append("terminate_child"))
        monkeypatch.setattr(wake.signal, "signal", lambda *a: None)
        monkeypatch.setattr(wake, "detection_loop", lambda *a, **k: None)

        captured = {}

        def fake_signal(sig, handler):
            captured[sig] = handler

        monkeypatch.setattr(wake.signal, "signal", fake_signal)

        wake.main([])   # not --detect-only -> a real AnswerWorker is built

        assert wake.signal.SIGTERM in captured
        with pytest.raises(SystemExit) as excinfo:
            captured[wake.signal.SIGTERM]()
        assert excinfo.value.code == 0
        # Child must be reaped before the mic stream and detector go down.
        assert events == ["terminate_child", "stream_stop", "detector_delete"]


class FakeConnectionClosed(Exception):
    """Stand-in for websockets.ConnectionClosed — same role, no dependency."""


class FakeWSConnection:
    """Fake Deepgram websocket: yields queued messages, records sends.

    If `raise_send_after` is set, every send() call once the running count
    exceeds it raises FakeConnectionClosed instead of accepting the frame —
    simulating the server hanging up mid-stream.
    """

    def __init__(self, incoming, raise_send_after=None):
        self._incoming = list(incoming)
        self.sent = []
        self._send_count = 0
        self.raise_send_after = raise_send_after

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._incoming:
            raise StopAsyncIteration
        return self._incoming.pop(0)

    async def send(self, data):
        self._send_count += 1
        if (self.raise_send_after is not None
                and self._send_count > self.raise_send_after):
            raise FakeConnectionClosed("closed by peer")
        self.sent.append(data)


class FakeConnectCM:
    """Async context manager standing in for websockets.connect(...)."""

    def __init__(self, ws):
        self._ws = ws

    async def __aenter__(self):
        return self._ws

    async def __aexit__(self, *exc_info):
        return False


def fake_websockets_module(ws):
    mod = types.SimpleNamespace(
        connect=None,
        ConnectionClosed=FakeConnectionClosed,
        connect_urls=[],
    )

    def connect(url, **kwargs):
        mod.connect_urls.append(url)
        return FakeConnectCM(ws)

    mod.connect = connect
    return mod


class FakeMicStream:
    """Serves one fixed-size chunk per read() — exactly one Deepgram frame."""

    def __init__(self, chunk_bytes):
        self._chunk = chunk_bytes

    def read(self, timeout=0.5):
        return self._chunk


def _results_message(transcript, is_final=True, speech_final=False):
    return json.dumps({
        "type": "Results",
        "is_final": is_final,
        "speech_final": speech_final,
        "channel": {"alternatives": [{"transcript": transcript}]},
    })


class TestPlayChirp:
    def test_chirp_plays_locally_via_paplay(self, wake, monkeypatch, tmp_path):
        """The ack chirp must be near-instant: it plays via paplay directly,
        not through the API's beak pipeline (multi-second latency, observed
        10s timeouts losing chirps entirely)."""
        chirp_path = tmp_path / "chirp.wav"
        _write_silence_wav(chirp_path, 0.5)
        monkeypatch.setattr(wake, "CHIRP_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_chirp_pool_cache", None)
        spawned = []
        monkeypatch.setattr(
            wake.subprocess, "Popen",
            lambda argv, **kw: spawned.append(argv) or types.SimpleNamespace())
        wake.play_chirp()
        (argv,) = spawned
        assert argv[0] == "paplay"
        assert argv[1] == str(chirp_path)

    def test_no_chirps_no_crash(self, wake, monkeypatch, tmp_path):
        monkeypatch.setattr(wake, "CHIRP_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_chirp_pool_cache", None)
        wake.play_chirp()          # must not raise (empty dir)


class TestShortChirpPool:
    """Real WAVs on disk — the earlier TestPlayChirp mocks used nonexistent
    paths, so every file failed wave.open() and the fallback fired by
    accident; the duration filter itself was never exercised."""

    def test_long_file_excluded_short_file_kept(self, wake, monkeypatch,
                                                 tmp_path):
        short_path = tmp_path / "short.wav"
        long_path = tmp_path / "long.wav"
        _write_silence_wav(short_path, 0.5)
        _write_silence_wav(long_path, 3.0)
        monkeypatch.setattr(wake, "CHIRP_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_chirp_pool_cache", None)

        pool = wake._short_chirp_pool()

        assert str(short_path) in pool
        assert str(long_path) not in pool

    def test_all_long_pool_falls_back_to_n_shortest(self, wake, monkeypatch,
                                                     tmp_path):
        durations = {"a": 2.0, "b": 3.0, "c": 4.0, "d": 5.0, "e": 6.0}
        paths = {}
        for name, secs in durations.items():
            p = tmp_path / f"{name}.wav"
            _write_silence_wav(p, secs)
            paths[name] = str(p)
        monkeypatch.setattr(wake, "CHIRP_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_chirp_pool_cache", None)

        pool = wake._short_chirp_pool()

        assert len(pool) == wake.FALLBACK_POOL_SIZE
        # Shortest 3 of a/b/c/d/e (2s, 3s, 4s) — not the full 5-file pool.
        assert set(pool) == {paths["a"], paths["b"], paths["c"]}

    def test_unreadable_file_excluded_from_filter_and_fallback(
            self, wake, monkeypatch, tmp_path):
        good = tmp_path / "good.wav"
        _write_silence_wav(good, 3.0)          # long -> not in the "short" gate
        garbage = tmp_path / "garbage.wav"
        garbage.write_bytes(b"not a real wav file")
        monkeypatch.setattr(wake, "CHIRP_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_chirp_pool_cache", None)

        pool = wake._short_chirp_pool()

        assert str(garbage) not in pool
        # Only the measurable file reaches the fallback.
        assert pool == [str(good)]

    def test_cache_second_call_does_not_rescan(self, wake, monkeypatch,
                                                tmp_path):
        _write_silence_wav(tmp_path / "a.wav", 0.5)
        monkeypatch.setattr(wake, "CHIRP_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_chirp_pool_cache", None)

        calls = []
        real_open = wake.wave.open

        def counting_open(*a, **k):
            calls.append(1)
            return real_open(*a, **k)

        monkeypatch.setattr(wake.wave, "open", counting_open)

        first = wake._short_chirp_pool()
        second = wake._short_chirp_pool()

        assert first == second
        assert len(calls) == 1

    def test_empty_dir_yields_empty_pool_and_play_chirp_noop(
            self, wake, monkeypatch, tmp_path):
        monkeypatch.setattr(wake, "CHIRP_DIR", str(tmp_path))
        monkeypatch.setattr(wake, "_chirp_pool_cache", None)

        assert wake._short_chirp_pool() == []

        spawned = []
        monkeypatch.setattr(wake.subprocess, "Popen",
                            lambda *a, **k: spawned.append(a))
        wake.play_chirp()
        assert spawned == []


class TestTranscribeStream:
    """Covers the endpointing early-exit and the partial-result-on-drop fix."""

    def test_speech_final_ends_capture_well_before_max_rec(self, wake,
                                                            monkeypatch):
        ws = FakeWSConnection([
            _results_message("mai tai please", is_final=True,
                             speech_final=True),
        ])
        monkeypatch.setattr(wake, "websockets", fake_websockets_module(ws))
        stream = FakeMicStream(b"\x00" * wake.DG_CHUNK_BYTES)

        t0 = time.time()
        text = wake.transcribe_stream(stream, "dgkey", max_rec=20)
        elapsed = time.time() - t0

        assert text == "mai tai please"
        # Generous margin — real early exit should take milliseconds, not
        # anywhere near the 20s max_rec.
        assert elapsed < 3.0, f"did not exit early: took {elapsed:.2f}s"

    def test_connection_closed_on_send_still_returns_partial(self, wake,
                                                              monkeypatch):
        ws = FakeWSConnection(
            [_results_message("mai tai", is_final=True, speech_final=False)],
            raise_send_after=0,   # first send() call already raises
        )
        monkeypatch.setattr(wake, "websockets", fake_websockets_module(ws))
        stream = FakeMicStream(b"\x00" * wake.DG_CHUNK_BYTES)

        text = wake.transcribe_stream(stream, "dgkey", max_rec=20)

        assert text == "mai tai"

    def test_url_pairs_utterance_end_ms_with_interim_true(self, wake,
                                                           monkeypatch):
        """Deepgram 400-rejects utterance_end_ms with interim_results=false
        (found live), and with interim_results=false alone, speech_final never
        arrived in time — a live capture ran the full 20s. interim=true gives
        both end-of-speech signals (speech_final and UtteranceEnd)."""
        ws = FakeWSConnection([
            _results_message("x", is_final=True, speech_final=True),
        ])
        fake_mod = fake_websockets_module(ws)
        monkeypatch.setattr(wake, "websockets", fake_mod)
        wake.transcribe_stream(FakeMicStream(b"\x00" * wake.DG_CHUNK_BYTES),
                               "dgkey", max_rec=20)
        (url,) = fake_mod.connect_urls
        assert "interim_results=true" in url
        assert "endpointing=" in url
        assert "utterance_end_ms=" in url

    def test_interim_results_are_not_collected(self, wake, monkeypatch):
        """With interim_results=true live, non-final partials stream in
        constantly — only is_final transcripts may reach the query."""
        ws = FakeWSConnection([
            _results_message("mai", is_final=False),
            _results_message("mai tai", is_final=False),
            _results_message("mai tai please", is_final=True,
                             speech_final=True),
        ])
        monkeypatch.setattr(wake, "websockets", fake_websockets_module(ws))
        text = wake.transcribe_stream(
            FakeMicStream(b"\x00" * wake.DG_CHUNK_BYTES), "dgkey", max_rec=20)
        assert text == "mai tai please"

    def test_utterance_end_message_ends_capture(self, wake, monkeypatch):
        """A final without speech_final followed by UtteranceEnd must still
        exit early — UtteranceEnd is the second end-of-speech signal."""
        ws = FakeWSConnection([
            _results_message("mai tai please", is_final=True,
                             speech_final=False),
            json.dumps({"type": "UtteranceEnd"}),
        ])
        monkeypatch.setattr(wake, "websockets", fake_websockets_module(ws))
        t0 = time.time()
        text = wake.transcribe_stream(
            FakeMicStream(b"\x00" * wake.DG_CHUNK_BYTES), "dgkey", max_rec=20)
        elapsed = time.time() - t0
        assert text == "mai tai please"
        assert elapsed < 3.0, f"did not exit early: took {elapsed:.2f}s"

    def test_stalled_socket_times_out_returns_none(self, wake, monkeypatch):
        """A connection that never yields a final/UtteranceEnd signal must
        not deafen the detection thread forever — the overall session is
        bounded by asyncio.wait_for(max_rec + DG_SESSION_GRACE), and on
        timeout transcribe_stream returns None like every other failure
        path."""
        wait_for_calls = []

        async def fake_wait_for(aw, timeout):
            wait_for_calls.append(timeout)
            # Cancel and retrieve the gathering future's result so asyncio
            # doesn't log a spurious "exception was never retrieved".
            aw.cancel()
            try:
                await aw
            except BaseException:
                pass
            raise wake.asyncio.TimeoutError()

        monkeypatch.setattr(wake.asyncio, "wait_for", fake_wait_for)
        # incoming=[] would hang for real (StopAsyncIteration never fires
        # while send() also stalls) — irrelevant here since wait_for is
        # faked, but keeps the fixture honest about what it stands in for.
        ws = FakeWSConnection([])
        monkeypatch.setattr(wake, "websockets", fake_websockets_module(ws))
        stream = FakeMicStream(b"\x00" * wake.DG_CHUNK_BYTES)

        said = []
        monkeypatch.setattr(wake, "say", said.append)

        text = wake.transcribe_stream(stream, "dgkey", max_rec=20)

        assert text is None
        assert wait_for_calls == [20 + wake.DG_SESSION_GRACE]
        # str(TimeoutError()) is "" — the old generic handler logged a bare
        # "[dg err: ]" with zero information. The timeout path must name
        # itself and say how long it waited.
        (msg,) = said
        assert "timeout" in msg.lower()
        assert "30" in msg   # max_rec(20) + DG_SESSION_GRACE(10)
        assert msg.strip() != "[dg err: ]"

    def test_generic_failure_logs_exception_type_not_blank(self, wake,
                                                            monkeypatch):
        """Some exceptions (like bare TimeoutError) stringify to "" — the
        generic handler must still name the exception type so a blank
        message can be traced back to its cause."""
        class WeirdError(Exception):
            def __str__(self):
                return ""

        def boom(*a, **k):
            raise WeirdError()

        monkeypatch.setattr(wake, "websockets",
                            types.SimpleNamespace(connect=boom))
        said = []
        monkeypatch.setattr(wake, "say", said.append)
        stream = FakeMicStream(b"\x00" * wake.DG_CHUNK_BYTES)

        text = wake.transcribe_stream(stream, "dgkey", max_rec=20)

        assert text is None
        (msg,) = said
        assert "WeirdError" in msg

    def test_real_wait_for_times_out_on_a_stalled_socket(self, wake,
                                                          monkeypatch):
        """Drives the REAL asyncio.wait_for (not a stub) by shrinking
        DG_SESSION_GRACE and max_rec, against a fake socket that never
        yields anything — confirms the timeout actually bounds a hang and
        isn't just wired up on paper."""
        monkeypatch.setattr(wake, "DG_SESSION_GRACE", 0.05)

        class HangingWS:
            def __aiter__(self):
                return self

            async def __anext__(self):
                await wake.asyncio.sleep(3600)
                raise StopAsyncIteration   # pragma: no cover

            async def send(self, data):
                pass

        monkeypatch.setattr(
            wake, "websockets", fake_websockets_module(HangingWS()))
        stream = FakeMicStream(b"\x00" * wake.DG_CHUNK_BYTES)

        t0 = time.time()
        text = wake.transcribe_stream(stream, "dgkey", max_rec=0.05)
        elapsed = time.time() - t0

        assert text is None
        assert elapsed < 2.0, f"real wait_for did not bound the hang: {elapsed:.2f}s"


class TestAnswerWorker:
    """AnswerWorker runs the ask-bird dispatch off the detection thread."""

    def test_runs_target_then_stops_animation(self, wake, monkeypatch):
        events = []
        monkeypatch.setattr(wake, "stop_body_animation",
                            lambda: events.append("stop_anim"))
        w = wake.AnswerWorker(target=lambda text: events.append(f"ask:{text}"))
        assert w.busy() is False
        assert w.start("mai tai") is True
        w.join(timeout=5)
        assert events == ["ask:mai tai", "stop_anim"]
        assert w.busy() is False

    def test_refuses_second_start_while_busy(self, wake, monkeypatch):
        monkeypatch.setattr(wake, "stop_body_animation", lambda: None)
        release = threading.Event()
        w = wake.AnswerWorker(target=lambda text: release.wait(5))
        assert w.start("one") is True
        assert w.busy() is True
        assert w.start("two") is False
        release.set()
        w.join(timeout=5)
        assert w.busy() is False

    def test_stops_animation_even_if_target_raises(self, wake, monkeypatch):
        events = []
        monkeypatch.setattr(wake, "stop_body_animation",
                            lambda: events.append("stop_anim"))

        def boom(text):
            raise RuntimeError("ask-bird exploded")

        w = wake.AnswerWorker(target=boom)
        w.start("q")
        w.join(timeout=5)
        assert "stop_anim" in events
        assert w.busy() is False


class FakeAskBirdPopen:
    """Stands in for the ask-bird child Popen. communicate()/wait() block on
    a shared release event, like real blocking process I/O, so tests can
    assert termination behavior while the child is "still running"."""

    def __init__(self):
        self.terminated = False
        self.killed = False
        self._release = threading.Event()
        self.returncode = None

    def communicate(self, timeout=None):
        if not self._release.wait(timeout):
            raise subprocess.TimeoutExpired(cmd="ask-bird", timeout=timeout)
        return ("ok\n", "")

    def wait(self, timeout=None):
        if not self._release.wait(timeout):
            raise subprocess.TimeoutExpired(cmd="ask-bird", timeout=timeout)
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15
        self._release.set()

    def kill(self):
        self.killed = True
        self.returncode = -9
        self._release.set()

    def poll(self):
        return self.returncode


class TestOrphanChildCleanup:
    """The AnswerWorker's ask-bird child is a separate OS process — killing
    nigel-wake does not kill it. terminate_child() (wired into main()'s
    SIGTERM/SIGINT cleanup) must reap it instead of leaving it orphaned."""

    def test_default_target_tracks_and_terminates_live_child(
            self, wake, monkeypatch):
        proc = FakeAskBirdPopen()
        monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **k: proc)
        monkeypatch.setattr(wake, "stop_body_animation", lambda: None)

        worker = wake.AnswerWorker()
        assert worker.start("mai tai") is True

        deadline = time.time() + 2
        while worker._child is None and time.time() < deadline:
            time.sleep(0.01)
        assert worker._child is proc, "child was never tracked"

        worker.terminate_child()
        worker.join(timeout=2)

        assert proc.terminated is True
        assert worker.busy() is False

    def test_terminate_child_is_noop_when_nothing_running(self, wake):
        worker = wake.AnswerWorker()
        worker.terminate_child()          # must not raise

    def test_terminate_child_is_noop_after_child_already_exited(
            self, wake):
        """Must hit the `proc.poll() is not None` branch, not `proc is None`.

        dispatch_ask_bird's on_start callback fires with None once the
        child exits (see dispatch_ask_bird's finally block), so running the
        exit through the worker's own start()/join() clears self._child back
        to None before terminate_child() is ever called -- that only
        re-exercises the proc-is-None branch already covered by
        test_terminate_child_is_noop_when_nothing_running. Setting a fake
        child directly, with a poll() that reports it already exited but
        still registered as self._child, deliberately hits the other
        branch instead.
        """
        proc = FakeAskBirdPopen()
        proc.returncode = 0               # exited on its own, still registered

        worker = wake.AnswerWorker()
        worker._child = proc

        worker.terminate_child()

        assert proc.terminated is False   # already-exited child untouched
        assert proc.killed is False

    def test_terminate_child_falls_back_to_kill(self, wake, monkeypatch):
        """If terminate() doesn't stop it in time, kill() finishes the job."""
        class StubbornPopen(FakeAskBirdPopen):
            def terminate(self):
                self.terminated = True    # does NOT release -> wait() times out

        proc = StubbornPopen()
        monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **k: proc)
        monkeypatch.setattr(wake, "stop_body_animation", lambda: None)

        worker = wake.AnswerWorker()
        worker.start("mai tai")
        deadline = time.time() + 2
        while worker._child is None and time.time() < deadline:
            time.sleep(0.01)

        worker.terminate_child(wait_timeout=0.05)

        assert proc.terminated is True
        assert proc.killed is True
        worker.join(timeout=2)


class TestDetectionLoopBusy:
    """While an answer is in flight, detection keeps running but new wakes
    are swallowed instead of spawning a second interaction."""

    def _stream(self, wake, chunks):
        class S:
            def __init__(self):
                self.data = list(chunks)
                self.flushes = 0

            def read(self, timeout=1.0):
                return self.data.pop(0) if self.data else None

            def flush(self):
                self.flushes += 1
        return S()

    def test_detection_swallowed_while_busy(self, wake):
        stream = self._stream(wake, [b"\x00" * wake.DETECT_FRAME_BYTES])
        det = FakeDetector(hits={1})
        fired = []
        wake.detection_loop(stream, det, FakeGate(), lambda: fired.append(1),
                            running=lambda: bool(stream.data),
                            busy=lambda: True)
        assert fired == []

    def test_loop_keeps_consuming_frames_while_busy(self, wake):
        frames = [b"\x00" * wake.DETECT_FRAME_BYTES] * 3
        stream = self._stream(wake, frames)
        det = FakeDetector(hits={1, 2, 3})
        fired = []
        wake.detection_loop(stream, det, FakeGate(), lambda: fired.append(1),
                            running=lambda: bool(stream.data),
                            busy=lambda: True)
        assert fired == []
        assert det.calls == 3          # loop never stalled on the busy answer

    def test_not_busy_still_fires(self, wake):
        stream = self._stream(wake, [b"\x00" * wake.DETECT_FRAME_BYTES])
        det = FakeDetector(hits={1})
        fired = []
        wake.detection_loop(stream, det, FakeGate(), lambda: fired.append(1),
                            running=lambda: bool(stream.data) or not fired,
                            busy=lambda: False)
        assert fired == [1]

    def test_detector_reset_on_speech_transition(self, wake):
        """After Nigel stops talking, accumulated detector context (his own
        answer audio) is dropped so it can't produce a stale detection."""
        class ResettableDetector(FakeDetector):
            def __init__(self):
                super().__init__()
                self.resets = 0

            def reset(self):
                self.resets += 1

        class TransitionGate:
            def __init__(self):
                self.polls = 0

            def speaking(self):
                return False

            def poll_transition(self):
                self.polls += 1
                return self.polls == 1

        stream = self._stream(wake, [b"\x00" * wake.DETECT_FRAME_BYTES])
        det = ResettableDetector()
        wake.detection_loop(stream, det, TransitionGate(), lambda: None,
                            running=lambda: bool(stream.data))
        assert det.resets == 1


class TestHandleWakeAsync:
    """handle_wake hands the answer to the worker and returns immediately."""

    def _quiet(self, wake, monkeypatch):
        for fn in ("play_chirp", "start_listening_cue", "ensure_awake"):
            monkeypatch.setattr(wake, fn, lambda *a, **k: None)

    def test_dispatch_goes_through_worker(self, wake, monkeypatch):
        self._quiet(wake, monkeypatch)
        monkeypatch.setattr(wake, "transcribe_stream", lambda s, k: "mai tai")
        monkeypatch.setattr(
            wake, "dispatch_ask_bird",
            lambda text: pytest.fail("must not dispatch synchronously"))
        stopped = []
        monkeypatch.setattr(wake, "stop_body_animation",
                            lambda: stopped.append(1))
        started = []

        class W:
            def busy(self):
                return False

            def start(self, text):
                started.append(text)
                return True

        stream = types.SimpleNamespace(flush=lambda: None)
        wake.handle_wake(stream, "dg-key", worker=W())
        assert started == ["mai tai"]
        # animation stop belongs to the worker thread, not the capture path
        assert stopped == []

    def test_no_text_stops_animation_without_worker_start(self, wake,
                                                          monkeypatch):
        self._quiet(wake, monkeypatch)
        monkeypatch.setattr(wake, "transcribe_stream", lambda s, k: "")
        stopped = []
        monkeypatch.setattr(wake, "stop_body_animation",
                            lambda: stopped.append(1))
        started = []

        class W:
            def busy(self):
                return False

            def start(self, text):
                started.append(text)
                return True

        stream = types.SimpleNamespace(flush=lambda: None)
        wake.handle_wake(stream, "dg-key", worker=W())
        assert started == []
        assert stopped == [1]

    def test_legacy_sync_path_without_worker(self, wake, monkeypatch):
        self._quiet(wake, monkeypatch)
        monkeypatch.setattr(wake, "transcribe_stream", lambda s, k: "hello")
        events = []
        monkeypatch.setattr(wake, "dispatch_ask_bird",
                            lambda text: events.append(f"ask:{text}"))
        monkeypatch.setattr(wake, "stop_body_animation",
                            lambda: events.append("stop_anim"))
        stream = types.SimpleNamespace(flush=lambda: None)
        wake.handle_wake(stream, "dg-key")
        assert events == ["ask:hello", "stop_anim"]


class TestKeytermParams:
    """_keyterm_params: nova-3 keyterm prompting from cache index + canon."""

    def test_merges_index_keys_with_canon_terms(self, wake, tmp_path):
        index = tmp_path / "cache_index.json"
        index.write_text(json.dumps({"rum barrel": "x", "jungle bird": "y"}))
        params = wake._keyterm_params(index_path=str(index))
        assert "&keyterm=rum%20barrel" in params
        assert "&keyterm=jungle%20bird" in params
        assert "&keyterm=Don%20the%20Beachcomber" in params

    def test_dedupes_case_insensitively_keeping_first(self, wake, tmp_path):
        index = tmp_path / "cache_index.json"
        # "trader vic" collides with canon "Trader Vic"; canon spelling wins
        index.write_text(json.dumps({"trader vic": "x"}))
        params = wake._keyterm_params(index_path=str(index))
        assert params.count("keyterm=Trader%20Vic") == 1
        assert "keyterm=trader%20vic" not in params

    def test_fail_open_on_missing_index(self, wake, tmp_path):
        params = wake._keyterm_params(index_path=str(tmp_path / "nope.json"))
        assert "&keyterm=Don%20the%20Beachcomber" in params

    def test_fail_open_on_corrupt_index(self, wake, tmp_path):
        index = tmp_path / "cache_index.json"
        index.write_text("{not json")
        params = wake._keyterm_params(index_path=str(index))
        assert "&keyterm=Don%20the%20Beachcomber" in params

    def test_valid_but_wrong_shaped_json_is_ignored(self, wake, tmp_path):
        """A scalar must not TypeError out of the fail-open, and a bare
        string must not inject per-character garbage keyterms."""
        index = tmp_path / "cache_index.json"
        for wrong in ('null', '42', 'true', '"mai tai zombie painkiller"'):
            index.write_text(wrong)
            params = wake._keyterm_params(index_path=str(index))
            assert "&keyterm=Don%20the%20Beachcomber" in params
            assert "&keyterm=m&" not in params
            assert "&keyterm=a&" not in params

    def test_caps_at_deepgram_limit(self, wake, tmp_path):
        index = tmp_path / "cache_index.json"
        index.write_text(json.dumps({f"drink {i}": "x" for i in range(200)}))
        params = wake._keyterm_params(index_path=str(index))
        assert params.count("&keyterm=") == wake.MAX_KEYTERMS

    def test_skips_blank_keys(self, wake, tmp_path):
        index = tmp_path / "cache_index.json"
        index.write_text(json.dumps({"  ": "x", "mai tai": "y"}))
        params = wake._keyterm_params(index_path=str(index))
        assert "keyterm=&" not in params
        assert "&keyterm=mai%20tai" in params
