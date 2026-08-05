"""Tests for body movement during speech.

The body is motor1, the beak is motor2, so they don't contend. This runs from
the playback path rather than the animation daemons because those are paused
during speech (they share the beak motor) and their cadence is 15-45s — about
one shift per utterance. Driving it from playback also means it works in every
mode, including 'awake' where no daemon runs at all.
"""

import asyncio

import pytest

from nigel_api.audio import talking_body_loop
from nigel_api.config import NigelConfig


class FakeEsp:
    def __init__(self):
        self.cmds = []

    async def send_cmd(self, cmd):
        self.cmds.append(cmd)
        return "OK: fake"


def fast_cfg(**over):
    """Config with tiny intervals so tests finish quickly."""
    base = dict(talk_body_interval_min=0.01, talk_body_interval_max=0.02,
                talk_body_dur_min=0.01, talk_body_dur_max=0.01,
                talk_body_pwm_min=95, talk_body_pwm_max=150)
    base.update(over)
    return NigelConfig(**base)


class TestTalkingBody:
    def test_default_is_enabled(self):
        assert NigelConfig().talk_body is True

    def test_only_touches_motor1(self):
        """Must never touch motor2 — that would fight beak sync."""
        esp = FakeEsp()

        async def run():
            t = asyncio.create_task(talking_body_loop(esp, fast_cfg()))
            await asyncio.sleep(0.2)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

        asyncio.run(run())
        assert esp.cmds, "expected some body commands"
        assert all(c.startswith("motor1:") for c in esp.cmds), esp.cmds
        assert not any("motor2" in c for c in esp.cmds)

    def test_every_drive_is_followed_by_a_stop(self):
        esp = FakeEsp()

        async def run():
            t = asyncio.create_task(talking_body_loop(esp, fast_cfg()))
            await asyncio.sleep(0.25)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

        asyncio.run(run())
        # Walk the log: a forward/backward must be followed by a stop.
        driving = False
        for c in esp.cmds:
            if c.startswith("motor1:forward") or c.startswith("motor1:backward"):
                assert not driving, f"two drives with no stop between: {esp.cmds}"
                driving = True
            elif c.startswith("motor1:stop"):
                driving = False
        assert not driving, f"body left driving at the end: {esp.cmds}"

    def test_cancel_mid_gesture_still_stops_the_motor(self):
        """A body left driving after playback would keep pushing indefinitely."""
        esp = FakeEsp()

        async def run():
            # long gesture, so cancellation lands mid-drive
            cfg = fast_cfg(talk_body_dur_min=5.0, talk_body_dur_max=5.0)
            t = asyncio.create_task(talking_body_loop(esp, cfg))
            await asyncio.sleep(0.1)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

        asyncio.run(run())
        assert esp.cmds[-1] == "motor1:stop:0", esp.cmds

    def test_pwm_stays_in_the_configured_range(self):
        esp = FakeEsp()

        async def run():
            t = asyncio.create_task(
                talking_body_loop(esp, fast_cfg(talk_body_pwm_min=100,
                                                talk_body_pwm_max=120)))
            await asyncio.sleep(0.25)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

        asyncio.run(run())
        pwms = [int(c.split(":")[2]) for c in esp.cmds
                if c.startswith(("motor1:forward", "motor1:backward"))]
        assert pwms, esp.cmds
        assert all(100 <= p <= 120 for p in pwms), pwms

    def test_uses_both_directions_over_time(self):
        esp = FakeEsp()

        async def run():
            t = asyncio.create_task(talking_body_loop(esp, fast_cfg()))
            await asyncio.sleep(0.5)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

        asyncio.run(run())
        dirs = {c.split(":")[1] for c in esp.cmds if not c.startswith("motor1:stop")}
        assert dirs == {"forward", "backward"}, f"only moved {dirs}"

    def test_survives_a_transient_esp32_error(self):
        """A dropped command must not end body motion for the rest of speech.

        The ESP32 briefly disconnects now and then; an unhandled error here
        would leave Nigel standing still for the remainder of the utterance.
        """
        class Flaky(FakeEsp):
            async def send_cmd(self, cmd):
                self.cmds.append(cmd)
                if len(self.cmds) == 2:      # fail an early command
                    raise OSError("transient")
                return "OK: fake"

        esp = Flaky()
        survived = {"value": False}

        async def run():
            t = asyncio.create_task(talking_body_loop(esp, fast_cfg()))
            await asyncio.sleep(0.3)
            survived["value"] = not t.done()   # still looping despite the error
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

        asyncio.run(run())
        assert survived["value"], "the loop died on a transient error"
        drives = [c for c in esp.cmds
                  if c.startswith(("motor1:forward", "motor1:backward"))]
        assert len(drives) >= 2, f"no gestures after the failure: {esp.cmds}"
