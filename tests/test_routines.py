"""Tests for RoutineManager and the auto-mode routine-firing block.

Everything here runs against fakes: the pool cache and refresh script are
pointed at tmp_path, subprocess spawns are monkeypatched, and the ESP32 is a
command recorder. Nothing may touch ~/.nigel_cache or start a real process.
"""

import asyncio
import contextlib
import json
import signal
from types import SimpleNamespace

import pytest

from nigel_api import ask as ask_mod
from nigel_api import routines as routines_mod
from nigel_api.routines import RoutineManager


@pytest.fixture(autouse=True)
def no_real_spawns(monkeypatch, tmp_path):
    """Point the pool cache and refresher at tmp and record Popen calls.

    The refresher path defaults to ~/.local/bin/refresh_nigel_pool.py, which
    EXISTS on a dev machine — without this fixture a pool test would really
    launch it and write to the real cache.
    """
    popen_calls = []

    def fake_popen(argv, **kwargs):
        popen_calls.append(list(argv))
        return SimpleNamespace(pid=4242)

    monkeypatch.setattr(routines_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(routines_mod, "RECOMMEND_CACHE",
                        str(tmp_path / "recommend_cache.json"))
    monkeypatch.setattr(routines_mod, "POOL_REFRESH_SCRIPT",
                        str(tmp_path / "refresh_nigel_pool.py"))
    return popen_calls


def _write_cache(tmp_path, pool_name, entries):
    (tmp_path / "recommend_cache.json").write_text(
        json.dumps({pool_name: entries}))


class TestRegisterAndCall:
    def test_registered_routine_receives_kwargs(self):
        mgr = RoutineManager()
        seen = []

        async def routine(**kwargs):
            seen.append(kwargs)

        mgr.register("wave", routine)
        asyncio.run(mgr.call("wave", mood="chipper"))
        assert seen == [{"mood": "chipper"}]

    def test_unknown_routine_is_a_silent_noop(self):
        mgr = RoutineManager()
        asyncio.run(mgr.call("does-not-exist"))  # must not raise

    def test_list_names_and_pool_listing(self):
        mgr = RoutineManager()

        async def routine():
            pass

        mgr.register("plain", routine)
        mgr.register_pool_routine("_chatty")
        assert set(mgr.list_names()) == {"plain", "chatty"}
        assert mgr.list_pool_routines() == [
            {"name": "chatty", "pool_name": "_chatty"}]


class TestPoolRoutineWavPath:
    def test_wav_entry_plays_with_beak_sync_and_refreshes(
            self, tmp_path, no_real_spawns):
        wav = tmp_path / "clip.wav"
        wav.write_bytes(b"RIFF")
        _write_cache(tmp_path, "_chatty", [str(wav)])
        # Refresh script must exist for the background refresh to fire.
        (tmp_path / "refresh_nigel_pool.py").write_text("#!/usr/bin/env python3\n")

        esp = object()
        plays = []

        async def fake_play(esp32, path, **kwargs):
            plays.append((esp32, path, kwargs))

        mgr = RoutineManager()
        mgr.register_pool_routine("_chatty", esp32=esp, play_wav_func=fake_play)
        asyncio.run(mgr.call("chatty"))

        assert plays == [(esp, str(wav), {"quick": True})]
        # The used entry rides along by identity (its exact value), not by
        # index — an index captured at read time evicts the wrong entry when
        # refreshers overlap.
        assert no_real_spawns == [
            [str(tmp_path / "refresh_nigel_pool.py"), "_chatty",
             "--used-entry", str(wav)]]

    def test_wav_entry_without_player_refuses_loudly(
            self, tmp_path, caplog, no_real_spawns):
        wav = tmp_path / "clip.wav"
        wav.write_bytes(b"RIFF")
        _write_cache(tmp_path, "_chatty", [str(wav)])

        mgr = RoutineManager()
        mgr.register_pool_routine("_chatty")  # wiring bug: no esp32/play_wav
        with caplog.at_level("ERROR", logger="nigel_api.routines"):
            asyncio.run(mgr.call("chatty"))
        assert "refusing to play" in caplog.text

    def test_play_failure_is_logged_not_raised(self, tmp_path, caplog):
        wav = tmp_path / "clip.wav"
        wav.write_bytes(b"RIFF")
        _write_cache(tmp_path, "_chatty", [str(wav)])

        async def broken_play(esp32, path, **kwargs):
            raise RuntimeError("ESP32 went away")

        mgr = RoutineManager()
        mgr.register_pool_routine("_chatty", esp32=object(),
                                  play_wav_func=broken_play)
        with caplog.at_level("WARNING", logger="nigel_api.routines"):
            asyncio.run(mgr.call("chatty"))  # must not raise
        assert "play failed" in caplog.text


class TestPoolRoutineSpeakPiPath:
    def test_text_entry_shells_out_to_speak_pi(self, tmp_path, monkeypatch):
        _write_cache(tmp_path, "_chatty", ["Polly wants a daiquiri"])
        calls = []

        async def fake_run(argv, timeout_s, **kwargs):
            calls.append((list(argv), timeout_s, kwargs))
            return 0, b"", b""

        monkeypatch.setattr(routines_mod, "_run_subprocess", fake_run)
        mgr = RoutineManager()
        mgr.register_pool_routine("_chatty", esp32=object(),
                                  play_wav_func=lambda *a, **k: None)
        asyncio.run(mgr.call("chatty"))
        assert len(calls) == 1
        argv, timeout_s, kwargs = calls[0]
        assert argv == ["speak-pi", "Polly wants a daiquiri"]
        assert timeout_s == routines_mod.SPEAK_PI_TIMEOUT_S
        # kill_group=True: speak-pi is a shell script whose grandchildren
        # (edge_tts, beakplay/curl) must die too, not just the shell.
        assert kwargs["kill_group"] is True

    def test_hung_speak_pi_is_killed_and_loop_survives(
            self, tmp_path, monkeypatch, caplog, no_real_spawns):
        """A TTS that never returns must be killed after the timeout, and the
        routine must still run its tail (the background pool refresh) — the
        old code awaited the child with no timeout and stalled the auto
        daemon forever. This call site passes kill_group=True, so the real
        kill path is os.killpg on the child's process group, not proc.kill()
        — killing just the shell would leave speak-pi's beakplay/curl
        grandchildren running to speak the routine late over other audio.
        The group is sent SIGTERM first (so speak-pi's own EXIT trap can
        clean up its tmp files); this fake process "dies" the moment it's
        signaled, so only SIGTERM is ever sent — SIGKILL is a grace-period
        fallback covered separately on ask.py's _run_subprocess tests."""
        _write_cache(tmp_path, "_chatty", ["never renders"])
        (tmp_path / "refresh_nigel_pool.py").write_text("#!/usr/bin/env python3\n")

        class HangingProc:
            def __init__(self):
                self.killed = False
                self.returncode = None
                self.pid = 5150

            async def communicate(self):
                await asyncio.sleep(3600)

            def kill(self):
                self.killed = True
                self.returncode = -9

            async def wait(self):
                return self.returncode

        proc = HangingProc()
        killpg_calls = []

        async def fake_exec(*argv, **kwargs):
            return proc

        def fake_killpg(pgid, sig):
            killpg_calls.append((pgid, sig))
            proc.returncode = -9

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask_mod.os, "killpg", fake_killpg)
        monkeypatch.setattr(routines_mod, "SPEAK_PI_TIMEOUT_S", 0.05)

        mgr = RoutineManager()
        mgr.register_pool_routine("_chatty", esp32=object(),
                                  play_wav_func=lambda *a, **k: None)
        with caplog.at_level("WARNING", logger="nigel_api.routines"):
            asyncio.run(mgr.call("chatty"))  # must not raise

        assert killpg_calls == [(proc.pid, signal.SIGTERM)], \
            "timed-out speak-pi child's whole process group must be signaled"
        assert proc.killed is False, \
            "kill_group path must not also call proc.kill() directly"
        assert "timed out" in caplog.text
        # The routine carried on past the hang: refresh still fired, with the
        # used entry passed by identity.
        assert no_real_spawns == [
            [str(tmp_path / "refresh_nigel_pool.py"), "_chatty",
             "--used-entry", "never renders"]]


class TestWeatherRoutine:
    def test_hung_weather_quip_tts_is_killed_and_routine_returns(
            self, monkeypatch, caplog):
        """The weather routine's final speak-pi (the quip) used to be an
        unbounded `await speak.wait()` — an edge_tts network stall there
        blocked _run_auto inside routines.call forever. It must now be
        killed after the timeout, with the routine returning normally."""

        class QuickProc:
            def __init__(self, out):
                self._out = out
                self.returncode = 0

            async def communicate(self):
                return self._out, b""

        class HangingProc:
            def __init__(self):
                self.killed = False
                self.returncode = None
                self.pid = 6161

            async def communicate(self):
                await asyncio.sleep(3600)

            def kill(self):
                self.killed = True
                self.returncode = -9

            async def wait(self):
                return self.returncode

        speak_proc = HangingProc()
        killpg_calls = []

        async def fake_exec(*argv, **kwargs):
            if argv[0] == "speak-pi":
                return speak_proc
            if argv[0] == "hermes":
                return QuickProc(b"A fine day for a daiquiri.\n")
            return QuickProc(b"Rarotonga: 28C, sunny\n")

        def fake_killpg(pgid, sig):
            killpg_calls.append((pgid, sig))
            speak_proc.returncode = -9

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask_mod.os, "killpg", fake_killpg)
        monkeypatch.setattr(routines_mod, "SPEAK_PI_TIMEOUT_S", 0.05)

        with caplog.at_level("WARNING", logger="nigel_api.routines"):
            asyncio.run(routines_mod._weather_routine())  # must not raise

        # kill_group=True on this call site too: proc.kill() alone would
        # leave beakplay/curl running past the routine returning. The group
        # gets SIGTERM first (grace period for the EXIT trap); this fake
        # process "dies" the moment it's signaled, so only SIGTERM is sent.
        assert killpg_calls == [(speak_proc.pid, signal.SIGTERM)], \
            "timed-out quip speak-pi's whole process group must be signaled"
        assert speak_proc.killed is False, \
            "kill_group path must not also call proc.kill() directly"
        assert "Weather routine timed out" in caplog.text


# ── Auto-mode routine firing (daemon_manager._run_auto) ──


class FakeAutoEsp32:
    """Records commands; answers eye:status as idle so teardown is instant."""

    def __init__(self):
        self.commands = []

    async def send_cmd(self, cmd):
        self.commands.append(cmd)
        if cmd == "eye:status":
            return "OK: phase=idle"
        return "OK"


def _auto_schema():
    return SimpleNamespace(
        routines=[SimpleNamespace(pool="_testpool", weight=1.0)],
        routine_interval_min=0.0,
        routine_interval_max=0.0,
        blink_interval_min=999.0,
        blink_interval_max=999.0,
        squint_after_routine_chance=0.0,
    )


class FastNigelConf:
    talk_body = True
    talk_body_interval_min = 0.01
    talk_body_interval_max = 0.02
    talk_body_pwm_min = 110
    talk_body_pwm_max = 180
    talk_body_dur_min = 0.01
    talk_body_dur_max = 0.02


def _patch_auto_config(monkeypatch, talk_body=True):
    from nigel_api import config as config_mod

    cfg = SimpleNamespace(schemas={"chatty": _auto_schema()},
                          active_schema=None)
    ncfg = FastNigelConf()
    ncfg.talk_body = talk_body
    monkeypatch.setattr(config_mod, "read_auto_modes", lambda: cfg)
    monkeypatch.setattr(config_mod, "read_nigel_conf", lambda: ncfg)


def _drive_one_routine_fire(mgr, fake_routine):
    """Run _run_auto until the routine has fired once, then cancel."""

    async def scenario():
        fired = asyncio.Event()

        async def wrapped(**kwargs):
            await fake_routine(**kwargs)
            fired.set()

        mgr.routines.register("testpool", wrapped)
        task = asyncio.create_task(mgr._run_auto("chatty"))
        await asyncio.wait_for(fired.wait(), timeout=5)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


class TestRunAutoRoutineFire:
    def test_routine_fire_spawns_no_subprocess(self, monkeypatch):
        """The routine-firing block used to spawn nigel_body_anim.py, which
        drove motor1 concurrently with play_wav's talking-body loop — two
        drivers on one motor. It must never spawn a subprocess again."""
        from nigel_api import daemon_manager as dm

        spawned = []

        async def record_spawn(*argv, **kwargs):
            spawned.append(argv)
            raise AssertionError("auto loop spawned a subprocess")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", record_spawn)
        _patch_auto_config(monkeypatch)

        async def routine(**kwargs):
            pass

        mgr = dm.DaemonManager(FakeAutoEsp32())
        _drive_one_routine_fire(mgr, routine)
        assert spawned == []

    def test_warmup_runs_during_routine_and_is_torn_down_after(
            self, monkeypatch):
        """The subprocess's legitimate job — animating the pre-speech gap —
        is now animate_until_speaking, started before the routine and always
        cancelled once the routine returns so nothing drives motor1 into the
        squint (or the next playback)."""
        from nigel_api import daemon_manager as dm

        events = []

        async def fake_warmup(esp32, cfg, seconds):
            events.append(("warmup_start", seconds))
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                events.append(("warmup_cancelled",))
                raise

        monkeypatch.setattr(dm, "animate_until_speaking", fake_warmup)
        _patch_auto_config(monkeypatch)

        async def routine(**kwargs):
            await asyncio.sleep(0.05)
            events.append(("routine",))

        mgr = dm.DaemonManager(FakeAutoEsp32())
        _drive_one_routine_fire(mgr, routine)
        assert events[:3] == [("warmup_start", 30), ("routine",),
                              ("warmup_cancelled",)]

    def test_warmup_respects_talk_body_off(self, monkeypatch):
        """talk_body off must still the whole routine, matching play_wav's
        own gate on the same knob."""
        from nigel_api import daemon_manager as dm

        warmups = []

        async def fake_warmup(*args, **kwargs):
            warmups.append(args)

        monkeypatch.setattr(dm, "animate_until_speaking", fake_warmup)
        _patch_auto_config(monkeypatch, talk_body=False)

        async def routine(**kwargs):
            pass

        mgr = dm.DaemonManager(FakeAutoEsp32())
        _drive_one_routine_fire(mgr, routine)
        assert warmups == []


# ── active_schema persistence (last-selected memory) ──


class TestActiveSchemaMemory:
    """active_schema means "last selected schema" — the Mode card's Auto
    button resumes it, so leaving auto mode must not erase it."""

    def test_stop_auto_leaves_active_schema_alone(self, monkeypatch):
        from nigel_api import config as config_mod
        from nigel_api import daemon_manager as dm

        writes = []
        monkeypatch.setattr(config_mod, "write_auto_modes", writes.append)
        monkeypatch.setattr(
            dm, "read_auto_modes",
            lambda: SimpleNamespace(schemas={}, active_schema="chatty"))

        mgr = dm.DaemonManager(FakeAutoEsp32())
        asyncio.run(mgr.stop_auto())
        assert writes == []

    def test_start_auto_persists_selected_schema(self, monkeypatch):
        from nigel_api import config as config_mod
        from nigel_api import daemon_manager as dm

        cfg = SimpleNamespace(schemas={"chatty": _auto_schema()},
                              active_schema=None)
        writes = []
        monkeypatch.setattr(config_mod, "write_auto_modes", writes.append)
        monkeypatch.setattr(config_mod, "read_auto_modes", lambda: cfg)
        monkeypatch.setattr(dm, "read_auto_modes", lambda: cfg)

        async def scenario():
            mgr = dm.DaemonManager(FakeAutoEsp32())
            await mgr.start_auto("chatty")
            task = mgr._auto_task
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        asyncio.run(scenario())
        assert [w.active_schema for w in writes] == ["chatty"]
