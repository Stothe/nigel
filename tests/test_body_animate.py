"""Tests for the wake-time body animation (animate_until_speaking).

The bird used to stand statue-still from the wake chirp until the first clip
played: talking_body_loop only runs DURING playback, ask-bird's body_anim
fallback no-ops when the API is up, and the idle daemon is paused for the
conversation. animate_until_speaking fills that gap — gestures from the
moment the wake word lands, handing motor1 back the instant real playback
(and its own talking-body loop) begins.
"""

import asyncio
import os

from nigel_api import audio

_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeEsp:
    def __init__(self):
        self.cmds = []

    async def send_cmd(self, cmd):
        self.cmds.append(cmd)
        return "OK: fake"


class FastCfg:
    """talk_body settings shrunk so a test iteration fits in milliseconds."""
    talk_body_interval_min = 0.01
    talk_body_interval_max = 0.02
    talk_body_pwm_min = 110
    talk_body_pwm_max = 180
    talk_body_dur_min = 0.01
    talk_body_dur_max = 0.02


def test_gestures_flow_while_quiet():
    """While nothing is speaking, the body actually moves — and ends stopped."""
    esp = FakeEsp()

    asyncio.run(audio.animate_until_speaking(
        esp, FastCfg(), seconds=0.2, is_speaking=lambda: False, poll=0.02))

    moves = [c for c in esp.cmds
             if c.startswith("motor1:") and not c.startswith("motor1:stop")]
    assert moves, "no body movement while waiting for speech"
    assert esp.cmds[-1] == "motor1:stop:0", "motor left driving after animation"


def test_exits_as_soon_as_speech_starts():
    """The moment playback begins, the animation must yield motor1.

    _play_wav_inner starts its own talking_body_loop; two loops on one motor
    send opposing direction/stop commands. The wait_for is the assertion: if
    the animation ran out its full 10s instead of exiting on the flag, the
    timeout fails the test.
    """
    esp = FakeEsp()
    speaking = {"on": False}

    async def run():
        async def flip():
            await asyncio.sleep(0.05)
            speaking["on"] = True

        await asyncio.gather(
            asyncio.wait_for(
                audio.animate_until_speaking(
                    esp, FastCfg(), seconds=10.0,
                    is_speaking=lambda: speaking["on"], poll=0.01),
                timeout=1.0),
            flip(),
        )

    asyncio.run(run())


def test_respects_the_time_budget():
    """With no speech ever arriving, the animation still ends on its own —
    a failed capture must not leave the bird dancing indefinitely."""
    esp = FakeEsp()

    async def run():
        await asyncio.wait_for(
            audio.animate_until_speaking(
                esp, FastCfg(), seconds=0.1,
                is_speaking=lambda: False, poll=0.01),
            timeout=1.0)

    asyncio.run(run())
    assert esp.cmds[-1] == "motor1:stop:0"


def _moves(esp):
    return [c for c in esp.cmds
            if c.startswith("motor1:") and not c.startswith("motor1:stop")]


def test_thinking_gestures_flow_while_quiet():
    """With nothing playing, the thinking loop moves the body and ends with
    the motor stopped."""
    esp = FakeEsp()

    asyncio.run(audio.animate_while_thinking(
        esp, FastCfg(), seconds=0.2, is_speaking=lambda: False, poll=0.02))

    assert _moves(esp), "no body movement during the thinking wait"
    assert esp.cmds[-1] == "motor1:stop:0", "motor left driving after thinking"


def test_thinking_survives_speech_and_resumes_after():
    """The property that distinguishes this from animate_until_speaking: a
    stalling filler starting must NOT end the loop. It pauses (playback's own
    body loop owns motor1 then) and picks back up when the clip ends."""
    esp = FakeEsp()
    speaking = {"on": False}

    async def run():
        async def filler():
            # Clip out of the beak for a stretch mid-wait.
            await asyncio.sleep(0.06)
            speaking["on"] = True
            marker = len(esp.cmds)
            await asyncio.sleep(0.08)
            speaking["on"] = False
            return marker

        _, marker = await asyncio.gather(
            asyncio.wait_for(
                audio.animate_while_thinking(
                    esp, FastCfg(), seconds=0.4,
                    is_speaking=lambda: speaking["on"], poll=0.01),
                timeout=2.0),
            filler(),
        )
        return marker

    marker = asyncio.run(run())

    after = [c for c in esp.cmds[marker:]
             if c.startswith("motor1:") and not c.startswith("motor1:stop")]
    assert after, "thinking loop never resumed gesturing after the clip ended"


def test_thinking_holds_motor1_while_speaking():
    """While the flag is up the loop must send NO drive commands — playback's
    talking_body_loop owns motor1 and two writers send opposing commands."""
    esp = FakeEsp()

    async def run():
        task = asyncio.create_task(audio.animate_while_thinking(
            esp, FastCfg(), seconds=10.0, is_speaking=lambda: True, poll=0.01))
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    assert not _moves(esp), "thinking loop drove motor1 while a clip was playing"


def test_thinking_respects_the_time_budget():
    """With no stop call ever arriving, the loop still ends on its own."""
    esp = FakeEsp()

    async def run():
        await asyncio.wait_for(
            audio.animate_while_thinking(
                esp, FastCfg(), seconds=0.1,
                is_speaking=lambda: False, poll=0.01),
            timeout=1.0)

    asyncio.run(run())
    assert esp.cmds[-1] == "motor1:stop:0"


def test_thinking_cancel_leaves_motor_stopped():
    """/nigel/body/stop cancels the task; the bird must not be left driving."""
    esp = FakeEsp()

    async def run():
        task = asyncio.create_task(audio.animate_while_thinking(
            esp, FastCfg(), seconds=10.0, is_speaking=lambda: False, poll=0.01))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    assert esp.cmds[-1] == "motor1:stop:0"


def test_body_anim_script_falls_back_to_local_bridge(monkeypatch):
    """bin/nigel_body_anim.py's fallback host must be the local serial bridge.

    NIGEL_ESP32_HOST is the real configuration; the old esp-1.local fallback
    was a WiFi-era trap that only worked because the service env always
    overrode it."""
    import importlib.util

    monkeypatch.delenv("NIGEL_ESP32_HOST", raising=False)
    monkeypatch.delenv("NIGEL_ESP32_PORT", raising=False)
    spec = importlib.util.spec_from_file_location(
        "nigel_body_anim_under_test",
        os.path.join(_repo_root, "bin", "nigel_body_anim.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.ESP32_IP == "127.0.0.1"
    assert mod.ESP32_PORT == 5000
