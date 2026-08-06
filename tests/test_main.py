"""Tests for nigel_api.main's HTTP endpoints.

Currently covers /nigel/ask-with-alexa-tts only — the Alexa bit, and the
reason FakeHomeAssistant (tests/test_home_assistant.py) exists. Before this
file, that fake was defined and exercised only by its own self-tests, never
by an actual consumer.

**Why this file was rewritten.** It used to POST to `/nigel/ask-with-alexa`.
`ba0f559` renamed the route to `-tts` and reworked what it does — the Echo now
speaks the *time* with volume ducking around it, rather than echoing the
question — and did not touch these tests. They kept asserting a contract that
no longer existed and simply 404'd, which read as two flaky "Alexa tests"
rather than as zero coverage of the live endpoint. The assertions below are
written against the endpoint as it actually behaves.

home_assistant, ask_pipeline, daemon_mgr, esp32 and play_wav are all plain
module-level names in nigel_api.main (imported with `from . import x` /
`from .y import z`, not dependency-injected), so the simplest correct way to
substitute them is monkeypatch.setattr on the imported main module itself —
the endpoint looks each up as a global at call time, so this works cleanly.

Uses fastapi.testclient.TestClient (backed by httpx, both present in
.venv-dev).

Note on runtime: the endpoint contains real `asyncio.sleep` calls (0.2s
before the Alexa hand-off, then 0.1s + 1.5s inside alexa_sequence — about
1.8s per test that takes the Alexa branch). Patching `asyncio.sleep`
globally would reach into the anyio portal TestClient runs the app on, so
the `no_alexa_sleeps` fixture below instead swaps out main_module's own
`asyncio` name for a proxy whose sleep() fast-forwards to sleep(0) — the
real asyncio module (and the portal) is never touched. See _FastSleepAsyncio.
"""
import asyncio

import pytest
from fastapi.testclient import TestClient

from nigel_api import main as main_module
from tests.test_home_assistant import FakeHomeAssistant


class _FastSleepAsyncio:
    """Proxies the real asyncio module but fast-forwards sleep().

    Swapped in only for main_module's own `asyncio` name (see the
    no_alexa_sleeps fixture), so it changes what `nigel_api.main` sees when
    it does `asyncio.sleep(...)` without touching the real asyncio module —
    anything else in the process (including the anyio portal TestClient runs
    the app on) keeps its real, unmodified sleep().

    sleep() still awaits the real asyncio.sleep(0) rather than returning
    instantly, so it yields control back to the event loop once — preserving
    the interleaving between alexa_sequence's asyncio.create_task and the
    cached-audio playback it races against.
    """
    def __init__(self, real):
        self._real = real

    async def sleep(self, seconds):
        await self._real.sleep(0)

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture
def no_alexa_sleeps(monkeypatch):
    """Fast-forwards the ~1.8s of real asyncio.sleep the Alexa hand-off
    performs, without touching the real asyncio module (see
    _FastSleepAsyncio)."""
    monkeypatch.setattr(main_module, "asyncio", _FastSleepAsyncio(asyncio))


class FakeDaemonManager:
    """Records the lifecycle calls the endpoint makes around every request."""
    def __init__(self):
        self.calls = []

    async def pause_idle(self):
        self.calls.append("pause_idle")

    async def resume_idle(self):
        self.calls.append("resume_idle")

    async def blink_eyes(self, pwm, count=1):
        self.calls.append(("blink_eyes", pwm, count))
        return "OK: blink"


class FakeESP32:
    def __init__(self):
        self.cmds = []

    async def send_cmd(self, cmd):
        self.cmds.append(cmd)
        return "OK"


@pytest.fixture
def wired(monkeypatch):
    """Substitute every collaborator the alexa-tts endpoint reaches for.

    Returns the fakes so a test can assert against them. play_wav is stubbed
    to a no-op recorder: the endpoint only calls it when the pre-cached
    "Fine. Alexa, what time is it?" WAV exists on disk, which is a property of
    the machine running the tests, so the cached-audio path is exercised
    explicitly (see test_plays_cached_ask_audio_when_present) rather than left
    to chance.
    """
    fake_ha = FakeHomeAssistant()
    fake_daemon = FakeDaemonManager()
    fake_esp32 = FakeESP32()
    played = []

    async def fake_play_wav(esp32, path, **kwargs):
        played.append(path)

    monkeypatch.setattr(main_module, "home_assistant", fake_ha)
    monkeypatch.setattr(main_module, "daemon_mgr", fake_daemon)
    monkeypatch.setattr(main_module, "esp32", fake_esp32)
    monkeypatch.setattr(main_module, "play_wav", fake_play_wav)
    # Not the subject of these tests, and it writes to ~/.nigel_cache.
    monkeypatch.setattr(main_module.os.path, "exists", lambda p: False)
    # main_module.mode_mgr is the real, module-global ModeManager singleton
    # (not dependency-injected) — its touch() writes a live timestamp to the
    # real ~/.nigel_cache/mode_last_activity. Stub it so these tests never
    # touch that file.
    touch_calls = []
    async def fake_touch():
        touch_calls.append(True)
        return None
    monkeypatch.setattr(main_module.mode_mgr, "touch", fake_touch)

    return {
        "ha": fake_ha,
        "daemon": fake_daemon,
        "esp32": fake_esp32,
        "played": played,
        "monkeypatch": monkeypatch,
        "touch_calls": touch_calls,
    }


def set_pipeline(monkeypatch, **result):
    """Install a fake ask_pipeline returning `result`."""
    async def fake_ask_pipeline(question, esp32):
        return result
    monkeypatch.setattr(main_module, "ask_pipeline", fake_ask_pipeline)


class TestAskWithAlexaTts:
    def test_rejects_empty_question(self, wired):
        set_pipeline(wired["monkeypatch"], response="x", model="ask-bird")
        client = TestClient(main_module.app)

        resp = client.post("/nigel/ask-with-alexa-tts", json={"question": "   "})

        assert resp.status_code == 400
        # Rejected before any hardware or HA call.
        assert wired["ha"].calls == []
        assert wired["daemon"].calls == []

    def test_alexa_speaks_the_time_and_ducks_volume(self, wired, no_alexa_sleeps):
        """The whole point of the endpoint: Nigel answers, then the Echo says
        the time — loudly, then back to where the volume was."""
        set_pipeline(
            wired["monkeypatch"],
            response="it's four o'clock somewhere",
            duration_ms=12.0,
            model="ask-bird",
        )
        client = TestClient(main_module.app)

        resp = client.post(
            "/nigel/ask-with-alexa-tts", json={"question": "what time is it"}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["nigel_response"] == "it's four o'clock somewhere"
        assert body["model"] == "ask-bird"
        assert body["error"] is None
        assert body["alexa_response"].startswith("Alexa: It is ")

        kinds = [c[0] for c in wired["ha"].calls]
        assert kinds == [
            "alexa_get_volume",
            "alexa_set_volume",
            "alexa_speak",
            "alexa_set_volume",
        ]

        # Boosted to 14/15, then restored to the 0.5 the fake reports
        # (0.5 * 15 == 7, via the int() round-trip in the endpoint).
        boost, restore = [c for c in wired["ha"].calls if c[0] == "alexa_set_volume"]
        assert boost[1] == 14
        assert restore[1] == 7

        # And what it said is the time, matching alexa_response.
        spoken = next(c for c in wired["ha"].calls if c[0] == "alexa_speak")
        assert spoken[1].startswith("It is ")
        assert body["alexa_response"] == f"Alexa: {spoken[1]}"

    def test_gestures_while_handing_off_to_alexa(self, wired, no_alexa_sleeps):
        """A blink and a body move cover the pause before the Echo speaks."""
        set_pipeline(
            wired["monkeypatch"], response="sure", model="ask-bird"
        )
        client = TestClient(main_module.app)

        client.post("/nigel/ask-with-alexa-tts", json={"question": "what TIME is it"})

        assert any(
            isinstance(c, tuple) and c[0] == "blink_eyes"
            for c in wired["daemon"].calls
        )
        assert wired["esp32"].cmds == ["body:run:forward:180:400"]

    def test_alexa_not_invoked_and_error_surfaced_on_non_answer(self, wired):
        """No audio was produced, so Alexa must not chime in over silence."""
        set_pipeline(
            wired["monkeypatch"],
            response="Sorry, something went wrong.",
            duration_ms=5.0,
            model="error",
            error="ssh nigel.local ask-bird exited 255: connection refused",
        )
        client = TestClient(main_module.app)

        resp = client.post(
            "/nigel/ask-with-alexa-tts", json={"question": "what time is it"}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["model"] == "error"
        assert body["error"] == "ssh nigel.local ask-bird exited 255: connection refused"
        assert body["alexa_response"] is None
        assert wired["ha"].calls == []

    def test_alexa_silent_when_question_is_not_about_time(self, wired):
        """The Echo only handles the time gag. Everything else is Nigel's."""
        set_pipeline(
            wired["monkeypatch"], response="rum, lime, orgeat", model="ask-bird"
        )
        client = TestClient(main_module.app)

        resp = client.post(
            "/nigel/ask-with-alexa-tts", json={"question": "what is in a mai tai"}
        )

        assert resp.status_code == 200
        assert resp.json()["alexa_response"] is None
        assert wired["ha"].calls == []

    def test_ha_failure_is_reported_not_raised(self, wired, no_alexa_sleeps):
        """HA is a nice-to-have. If the Echo is unreachable Nigel's own answer
        still has to come back 200 — the failure rides along in the field."""
        wired["ha"].raises["alexa_get_volume:office_2"] = RuntimeError("HA down")
        set_pipeline(
            wired["monkeypatch"], response="half four", model="ask-bird"
        )
        client = TestClient(main_module.app)

        resp = client.post(
            "/nigel/ask-with-alexa-tts", json={"question": "what time is it"}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["nigel_response"] == "half four"
        # get_volume failing is caught and defaulted, so the sequence still
        # runs — what must not happen is a 500.
        assert body["alexa_response"] is not None

    def test_idle_daemon_is_paused_and_resumed(self, wired):
        """The daemons share motor2 with the beak, so idle has to be parked
        for the length of the request and put back afterwards."""
        set_pipeline(
            wired["monkeypatch"], response="rum", model="ask-bird"
        )
        client = TestClient(main_module.app)

        client.post("/nigel/ask-with-alexa-tts", json={"question": "what is rum"})

        assert wired["daemon"].calls[0] == "pause_idle"
        assert wired["daemon"].calls[-1] == "resume_idle"

    def test_idle_resumed_even_when_the_pipeline_raises(self, wired):
        """resume_idle lives in a finally: a pipeline blow-up must not leave
        the bird frozen with its daemons parked."""
        async def boom(question, esp32):
            raise RuntimeError("hermes died")
        wired["monkeypatch"].setattr(main_module, "ask_pipeline", boom)
        client = TestClient(main_module.app)

        with pytest.raises(RuntimeError, match="hermes died"):
            client.post(
                "/nigel/ask-with-alexa-tts", json={"question": "what time is it"}
            )

        assert wired["daemon"].calls == ["pause_idle", "resume_idle"]

    def test_plays_cached_ask_audio_when_present(self, wired, no_alexa_sleeps):
        """Nigel says his pre-cached "Fine. Alexa, what time is it?" line while
        the Echo spins up — that overlap is what makes the gag land."""
        wired["monkeypatch"].setattr(main_module.os.path, "exists", lambda p: True)
        set_pipeline(
            wired["monkeypatch"], response="ask her yourself", model="ask-bird"
        )
        client = TestClient(main_module.app)

        client.post("/nigel/ask-with-alexa-tts", json={"question": "what time is it"})

        assert wired["played"] == ["/tmp/nigel_fine_ask_cached.wav"]


class TestSpeakEndpoints:
    def test_prepare_rejects_empty_text(self, wired):
        client = TestClient(main_module.app)

        resp = client.post("/nigel/speak/prepare", json={"text": "   "})

        assert resp.status_code == 400

    def test_prepare_returns_total_and_fires_synthesize_job(self, wired):
        monkeypatch = wired["monkeypatch"]
        monkeypatch.setattr(main_module, "speak_prepare", lambda text: (3, {"fake": "job"}))

        fired = {"called": False, "job": None}
        async def fake_synth_job(job):
            fired["called"] = True
            fired["job"] = job
        monkeypatch.setattr(main_module, "speak_synthesize_job", fake_synth_job)

        client = TestClient(main_module.app)
        resp = client.post("/nigel/speak/prepare", json={"text": "Hi. There. Now."})

        assert resp.status_code == 200
        assert resp.json() == {"total": 3}
        # _fire_and_forget schedules a task rather than awaiting it inline,
        # so give the event loop one tick to run it before asserting.
        import time as _time
        for _ in range(50):
            if fired["called"]:
                break
            _time.sleep(0.01)
        assert fired["called"] is True
        assert fired["job"] == {"fake": "job"}, \
            "the job dict returned by speak_prepare() must be passed through to speak_synthesize_job()"

    def test_status_returns_the_job_snapshot(self, wired):
        monkeypatch = wired["monkeypatch"]
        monkeypatch.setattr(
            main_module, "speak_status",
            lambda: {"state": "synthesizing", "done": 1, "total": 3, "error": None},
        )

        client = TestClient(main_module.app)
        resp = client.get("/nigel/speak/status")

        assert resp.status_code == 200
        assert resp.json() == {"state": "synthesizing", "done": 1, "total": 3, "error": None}

    def test_play_returns_409_when_not_ready(self, wired):
        monkeypatch = wired["monkeypatch"]
        monkeypatch.setattr(
            main_module, "speak_status",
            lambda: {"state": "idle", "done": 0, "total": 0, "error": None},
        )

        client = TestClient(main_module.app)
        resp = client.post("/nigel/speak/play")

        assert resp.status_code == 409
        assert wired["daemon"].calls == [], \
            "must reject before touching the idle daemon"
        assert wired["touch_calls"] == [], \
            "must reject before touching the activity timer, same as a validation failure elsewhere"

    def test_play_touches_mode_activity_on_success(self, wired):
        """Prepare and Play can be minutes apart while the user reads their
        script — Play must refresh the mode-activity timeout itself rather
        than relying on Prepare's earlier touch()."""
        monkeypatch = wired["monkeypatch"]
        monkeypatch.setattr(
            main_module, "speak_status",
            lambda: {"state": "ready", "done": 2, "total": 2, "error": None},
        )
        async def fake_play(esp32):
            return {"ok": True, "duration_ms": 42.0}
        monkeypatch.setattr(main_module, "speak_play", fake_play)

        client = TestClient(main_module.app)
        resp = client.post("/nigel/speak/play")

        assert resp.status_code == 200
        assert wired["touch_calls"] == [True]

    def test_play_pauses_and_resumes_idle_daemon_around_playback(self, wired):
        monkeypatch = wired["monkeypatch"]
        monkeypatch.setattr(
            main_module, "speak_status",
            lambda: {"state": "ready", "done": 2, "total": 2, "error": None},
        )
        async def fake_play(esp32):
            return {"ok": True, "duration_ms": 42.0}
        monkeypatch.setattr(main_module, "speak_play", fake_play)

        client = TestClient(main_module.app)
        resp = client.post("/nigel/speak/play")

        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "duration_ms": 42.0}
        assert wired["daemon"].calls == ["pause_idle", "resume_idle"]


class TestAudioDrain:
    def test_drain_bumps_generation_without_touching_hardware(self, wired):
        """Drain drops the queue generation-style but sends NO stop commands —
        the playing clip (and its beak timeline) must run to its natural end."""
        from nigel_api import audio

        client = TestClient(main_module.app)
        before = audio._playback_generation

        resp = client.post("/nigel/audio/drain")

        assert resp.status_code == 200
        assert resp.json() == {"drained": True}
        assert audio._playback_generation == before + 1
        assert wired["esp32"].cmds == [], \
            "drain must not send beak/motor stop commands"


class TestBodyAnimate:
    def test_disabled_when_talk_body_off(self, wired):
        class Cfg:
            talk_body = False

        wired["monkeypatch"].setattr(main_module, "read_nigel_conf", lambda: Cfg())
        client = TestClient(main_module.app)

        resp = client.post("/nigel/body/animate")

        assert resp.status_code == 200
        assert resp.json()["animating"] is False

    def test_starts_runner_with_clamped_seconds(self, wired):
        class Cfg:
            talk_body = True

        runs = []

        async def fake_animate(esp32, cfg, seconds):
            runs.append(seconds)

        wired["monkeypatch"].setattr(main_module, "read_nigel_conf", lambda: Cfg())
        wired["monkeypatch"].setattr(
            main_module, "animate_until_speaking", fake_animate)
        client = TestClient(main_module.app)

        resp = client.post("/nigel/body/animate?seconds=999")

        assert resp.status_code == 200
        body = resp.json()
        assert body["animating"] is True
        assert body["seconds"] == 120.0

        # The runner task lingers past the request; body/stop reaps it so the
        # test leaves no pending task behind.
        client.post("/nigel/body/stop")


class TestBodyThink:
    """The thinking-phase loop: ask-bird fires this on a cache miss so the
    bird keeps moving through the whole LLM wait instead of dead-stopping
    between stalling fillers."""

    def test_disabled_when_talk_body_off(self, wired):
        class Cfg:
            talk_body = False

        wired["monkeypatch"].setattr(main_module, "read_nigel_conf", lambda: Cfg())
        client = TestClient(main_module.app)

        resp = client.post("/nigel/body/think")

        assert resp.status_code == 200
        assert resp.json()["thinking"] is False

    def test_starts_runner_with_clamped_seconds(self, wired):
        class Cfg:
            talk_body = True

        runs = []

        async def fake_think(esp32, cfg, seconds):
            runs.append(seconds)

        wired["monkeypatch"].setattr(main_module, "read_nigel_conf", lambda: Cfg())
        wired["monkeypatch"].setattr(
            main_module, "animate_while_thinking", fake_think)
        client = TestClient(main_module.app)

        resp = client.post("/nigel/body/think?seconds=9999")

        assert resp.status_code == 200
        body = resp.json()
        assert body["thinking"] is True
        assert body["seconds"] == 300.0

        client.post("/nigel/body/stop")

    def test_body_stop_reaps_think_task(self, wired):
        """ask-bird's answer path relies on /nigel/body/stop ending the
        thinking loop — otherwise it resumes gesturing after the answer and
        fights the idle daemon."""
        class Cfg:
            talk_body = True

        started = []

        async def fake_think(esp32, cfg, seconds):
            started.append(seconds)
            await asyncio.sleep(30)

        wired["monkeypatch"].setattr(main_module, "read_nigel_conf", lambda: Cfg())
        wired["monkeypatch"].setattr(
            main_module, "animate_while_thinking", fake_think)
        client = TestClient(main_module.app)

        client.post("/nigel/body/think?seconds=60")
        assert started == [60.0]

        resp = client.post("/nigel/body/stop")
        assert resp.status_code == 200
        task = main_module._body_think_task
        assert task is None


def test_speech_state_reflects_flag():
    """GET /nigel/speech/state mirrors speech_state.is_speaking()."""
    import asyncio
    from nigel_api import main, speech_state

    assert asyncio.run(main.get_speech_state()) == {"speaking": False}
    with speech_state.speaking():
        assert asyncio.run(main.get_speech_state()) == {"speaking": True}
    assert asyncio.run(main.get_speech_state()) == {"speaking": False}


class TestFindPoolConfig:
    """Task 9a: startup() and available_pools() used to check pool_config.json
    in different orders (~/.local/bin first vs ~/.nigel_cache first), so the
    registered routines and the dashboard's pool list could silently diverge.
    _find_pool_config() is now the single search used by both."""

    def _paths(self):
        import os
        return {
            "local_bin": os.path.expanduser("~/.local/bin/pool_config.json"),
            "cache": os.path.expanduser("~/.nigel_cache/pool_config.json"),
            "repo": os.path.expanduser("~/nigel-ask-bird/bin/pool_config.json"),
        }

    def test_prefers_local_bin_when_everything_exists(self, monkeypatch):
        p = self._paths()
        monkeypatch.setattr(main_module.os.path, "exists", lambda path: path in p.values())

        assert main_module._find_pool_config() == p["local_bin"]

    def test_falls_back_to_cache_when_local_bin_missing(self, monkeypatch):
        p = self._paths()
        present = {p["cache"], p["repo"]}
        monkeypatch.setattr(main_module.os.path, "exists", lambda path: path in present)

        assert main_module._find_pool_config() == p["cache"]

    def test_falls_back_to_repo_when_only_repo_exists(self, monkeypatch):
        p = self._paths()
        monkeypatch.setattr(main_module.os.path, "exists", lambda path: path == p["repo"])

        assert main_module._find_pool_config() == p["repo"]

    def test_returns_none_when_nothing_exists(self, monkeypatch):
        monkeypatch.setattr(main_module.os.path, "exists", lambda path: False)

        assert main_module._find_pool_config() is None


class TestCachedWavDuration:
    """Task 9b: /nigel/beak/test used to reopen every cached WAV on every
    click just to find the ~15s one. _cached_wav_duration() caches by
    (path, mtime_ns) so a repeat scan doesn't re-read unchanged files."""

    def _write_wav(self, path, duration_s, sample_rate=8000):
        import wave
        with wave.open(str(path), "w") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(b"\x00\x00" * int(sample_rate * duration_s))

    def test_returns_correct_duration(self, tmp_path):
        wav_path = tmp_path / "clip.wav"
        self._write_wav(wav_path, duration_s=2.0)

        main_module._wav_duration_cache.clear()
        assert main_module._cached_wav_duration(str(wav_path)) == pytest.approx(2.0)

    def test_second_call_is_served_from_cache_not_reread(self, tmp_path, monkeypatch):
        wav_path = tmp_path / "clip.wav"
        self._write_wav(wav_path, duration_s=3.0)
        main_module._wav_duration_cache.clear()

        calls = []
        real_wav_duration = main_module.wav_duration

        def counting(path):
            calls.append(path)
            return real_wav_duration(path)

        monkeypatch.setattr(main_module, "wav_duration", counting)

        first = main_module._cached_wav_duration(str(wav_path))
        second = main_module._cached_wav_duration(str(wav_path))

        assert first == second == pytest.approx(3.0)
        assert len(calls) == 1, "second lookup should hit the cache, not reopen the WAV"

    def test_invalidates_when_file_is_replaced(self, tmp_path):
        import os
        wav_path = tmp_path / "clip.wav"
        self._write_wav(wav_path, duration_s=1.0)
        main_module._wav_duration_cache.clear()

        first = main_module._cached_wav_duration(str(wav_path))

        self._write_wav(wav_path, duration_s=4.0)
        # Bump mtime_ns explicitly — filesystem mtime resolution can be
        # coarser than the write-then-stat gap in a fast test run.
        st = os.stat(wav_path)
        os.utime(wav_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

        second = main_module._cached_wav_duration(str(wav_path))

        assert first == pytest.approx(1.0)
        assert second == pytest.approx(4.0)

    def test_returns_none_for_missing_file(self, tmp_path):
        main_module._wav_duration_cache.clear()
        assert main_module._cached_wav_duration(str(tmp_path / "nope.wav")) is None


class TestBodyAnimateCancelRace:
    """Task 9f: a second /nigel/body/animate call used to cancel the running
    task without awaiting it, so the old loop's motor1:stop:0 cancel-path
    could land after the new loop's first command. Now the old task is
    awaited (CancelledError suppressed) before the new one starts."""

    def test_second_call_awaits_the_cancelled_task_before_starting_a_new_one(self, wired):
        """Calls body_animate() directly (not via TestClient): TestClient's
        no-context-manager mode spins up a fresh portal per request, which
        force-cancels any detached task at request teardown regardless of
        this fix — that would mask the very race being tested. Awaiting the
        handler coroutines directly keeps both calls on one event loop, like
        production request handling does."""
        import asyncio

        class Cfg:
            talk_body = True

        events = []

        async def fake_animate(esp32, cfg, seconds):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                events.append("old-cancelled")
                raise
            finally:
                events.append("old-finally-done")

        wired["monkeypatch"].setattr(main_module, "read_nigel_conf", lambda: Cfg())
        wired["monkeypatch"].setattr(main_module, "animate_until_speaking", fake_animate)

        async def scenario():
            resp1 = await main_module.body_animate(seconds=5)
            assert resp1["animating"] is True

            # Let the event loop actually start the first task — it's only
            # scheduled, not running, right after create_task(). Real
            # requests are separated by round-trip time, so in production
            # the first task has always started by the time a second
            # request lands; a bare `asyncio.sleep(0)` reproduces that here.
            await asyncio.sleep(0)

            # By the time this second call returns, the first task's
            # cancellation must have fully unwound — including its finally
            # block — before a new task is created. Without the fix, both
            # events are still pending here (the cancel was fired but never
            # awaited).
            resp2 = await main_module.body_animate(seconds=5)
            assert resp2["animating"] is True

            assert events == ["old-cancelled", "old-finally-done"]

            # Clean up the second (still-running) task.
            await main_module.body_stop()

        asyncio.run(scenario())
