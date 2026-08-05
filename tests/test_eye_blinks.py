"""Tests for counted-blink and park-closed eye logic in DaemonManager.

FakeEyeESP32 mirrors the real ESP32Connection contract (tests/test_switchtest.py
sets the precedent): send_cmd() never raises, always returns an "OK:"/"ERR:"
string. eye:status responses are scripted per call so tests can walk the
firmware through phase transitions.

House style: no pytest-asyncio in this repo — sync test functions wrap the
coroutine under test in asyncio.run() (see tests/test_switchtest.py).
"""
import asyncio

from nigel_api.daemon_manager import DaemonManager

IDLE_STATUS = (
    "OK: eye=open raw=1 pin=32 edges=100 held_ms=5 phase=idle pulses=10 "
    "closed=5 cycles=5 closed_sw=yes closed_raw=1 closed_pin=25 want=0 "
    "result=done cycle_ms=320 debounce_ms=5"
)
RUNNING_STATUS = IDLE_STATUS.replace("phase=idle", "phase=running")
UNSEEN_STATUS = IDLE_STATUS.replace("closed_sw=yes", "closed_sw=unseen")


class FakeEyeESP32:
    """Logs every command; answers eye:status from a script, then a default.

    status_script entries are consumed one per eye:status call; when the
    script runs dry, default_status answers every subsequent poll.
    """

    def __init__(self, status_script=None, default_status=IDLE_STATUS):
        self.commands = []
        self.status_script = list(status_script or [])
        self.default_status = default_status

    async def send_cmd(self, cmd):
        self.commands.append(cmd)
        if cmd == "eye:status":
            if self.status_script:
                return self.status_script.pop(0)
            return self.default_status
        return "OK: ack"


class TestEyeStatusHelpers:
    def test_eye_status_returns_ok_line(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        assert asyncio.run(mgr._eye_status()) == IDLE_STATUS

    def test_eye_status_returns_none_on_err(self):
        class DeadESP32(FakeEyeESP32):
            async def send_cmd(self, cmd):
                self.commands.append(cmd)
                return "ERR: no route to host"

        mgr = DaemonManager(DeadESP32())
        assert asyncio.run(mgr._eye_status()) is None

    def test_wait_eye_idle_true_when_idle_reached(self):
        esp = FakeEyeESP32(status_script=[RUNNING_STATUS, RUNNING_STATUS])
        mgr = DaemonManager(esp)
        assert asyncio.run(mgr._wait_eye_idle(2.0)) is True

    def test_wait_eye_idle_false_on_timeout(self):
        esp = FakeEyeESP32(default_status=RUNNING_STATUS)
        mgr = DaemonManager(esp)
        assert asyncio.run(mgr._wait_eye_idle(0.3)) is False


class BlinkCfg:
    """Only the field the counted blink reads."""
    blink_pwm = 150


class TestCountedBlink:
    def test_blink_sends_counted_command_then_parks(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        asyncio.run(mgr._do_blink(BlinkCfg()))
        assert "eye:blink:1:150" in esp.commands
        # park happens after the blink command
        assert esp.commands.index("eye:open") > esp.commands.index("eye:blink:1:150")
        # the old blind-timed path is gone
        assert not any(c.startswith("motor2:backward") for c in esp.commands)

    def test_blink_primes_cap_when_closed_switch_unseen(self):
        # First status poll (the pre-blink check) reports closed_sw=unseen —
        # the post-reboot state where blink PWM is capped at 180. eye:close
        # itself is refused while unseen, so the primer is a capped counted
        # blink (eye:blink:1:180), not eye:close.
        esp = FakeEyeESP32(status_script=[UNSEEN_STATUS])
        mgr = DaemonManager(esp)
        asyncio.run(mgr._do_blink(BlinkCfg()))
        prime_at = esp.commands.index("eye:blink:1:180")
        blink_at = esp.commands.index("eye:blink:1:150")
        assert prime_at < blink_at
        # an eye:open lands between the primer and the main blink (the
        # reference seek back to true open)
        opens = [i for i, c in enumerate(esp.commands) if c == "eye:open"]
        assert any(prime_at < i < blink_at for i in opens)
        assert "eye:close" not in esp.commands

    def test_blink_skips_priming_when_closed_switch_seen(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        asyncio.run(mgr._do_blink(BlinkCfg()))
        assert "eye:close" not in esp.commands
        assert "eye:blink:1:180" not in esp.commands

    def test_blink_timeout_aborts_with_eye_stop(self):
        # Status never reaches idle after the blink command; give _do_blink a
        # first poll that says "yes, cap lifted" then permanent running.
        esp = FakeEyeESP32(default_status=RUNNING_STATUS,
                           status_script=[IDLE_STATUS])
        mgr = DaemonManager(esp)
        mgr._blink_wait_s = 0.3  # keep the test fast
        asyncio.run(mgr._do_blink(BlinkCfg()))
        assert "eye:stop" in esp.commands

    def test_double_blink_two_blinks_one_park(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        asyncio.run(mgr._do_double_blink(BlinkCfg()))
        assert esp.commands.count("eye:blink:1:150") == 2
        assert esp.commands.count("eye:open") == 1


class TestAutoBlinkDelegation:
    """Auto mode must emit counted eye:blink commands, never a blind
    motor2:backward — at PWM 255 a blind 200ms run free-runs several lid
    pulses. _do_blink_auto/_do_double_blink_auto are gone (see
    TestEyeBeat::test_auto_pass_through_wrappers_are_gone); auto mode now
    drives the same _eye_beat() every other loop uses, with
    AutoModeSchema's real random rolls pinned so the path taken is
    deterministic."""

    def test_plain_blink_path_emits_counted_command(self, monkeypatch):
        from nigel_api import daemon_manager as dm
        from nigel_api.config import AutoModeSchema

        # Both rolls high: skip double-blink, skip squint, land on a plain blink.
        monkeypatch.setattr(dm.random, "random", lambda: 0.99)
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        asyncio.run(mgr._eye_beat(AutoModeSchema()))
        assert "eye:blink:1:150" in esp.commands
        assert not any(c.startswith("motor2:backward") for c in esp.commands)

    def test_double_blink_path_emits_two_counted_commands(self, monkeypatch):
        from nigel_api import daemon_manager as dm
        from nigel_api.config import AutoModeSchema

        # First roll low: take the double-blink branch. uniform is pinned too
        # so the inter-blink sleep doesn't slow the test down.
        monkeypatch.setattr(dm.random, "random", lambda: 0.01)
        monkeypatch.setattr(dm.random, "uniform", lambda a, b: a)
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        asyncio.run(mgr._eye_beat(AutoModeSchema()))
        assert esp.commands.count("eye:blink:1:150") == 2
        assert not any(c.startswith("motor2:backward") for c in esp.commands)


class TestIdleLoopAndOpen:
    def test_open_eyes_seeks_open(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        status = asyncio.run(mgr.open_eyes())
        assert "eye:open" in esp.commands
        assert status.startswith("OK:")

    def _run_idle_briefly(self, mgr):
        """Let _run_idle spin ~0.8 s, then cancel it cleanly."""

        async def scenario():
            task = asyncio.get_event_loop().create_task(mgr._run_idle())
            await asyncio.sleep(0.8)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(scenario())

    def test_idle_loop_blinks(self, monkeypatch):
        from nigel_api import daemon_manager as dm
        from nigel_api.config import IdleConfig

        cfg = IdleConfig(blink_interval_min=0, blink_interval_max=0,
                         body_interval_min=9999, body_interval_max=9999,
                         twitch_interval_min=9999, twitch_interval_max=9999,
                         double_blink_chance=0.0, squint_chance=0.0)
        monkeypatch.setattr(dm, "read_idle_conf", lambda: cfg)

        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        self._run_idle_briefly(mgr)
        assert any(c.startswith("eye:blink:1:") for c in esp.commands)

    def test_cancelled_squint_parks_eyes_open(self, monkeypatch):
        """A squint cancelled mid-hold must not leave the bird visibly
        squinting.

        Regression: when `_do_squint`'s hold is interrupted by
        `CancelledError` (a mode change or daemon stop, not speech), it
        unwinds without running its own exit blink — that is intentional,
        the squint is soft. But the loop's `finally` block used to send only
        the two `motor*:stop:0` commands, never `eye:open`. The firmware has
        no auto-park and awake mode runs no daemon to clear it, so the bird
        would sit squinting until someone manually hit Open. `_park_eyes_open`
        in the `finally` fixes that; this test drives a real cancel mid-hold
        and checks the pose actually gets cleared.
        """
        from nigel_api import daemon_manager as dm
        from nigel_api.config import IdleConfig

        cfg = IdleConfig(blink_interval_min=0, blink_interval_max=0,
                         body_interval_min=9999, body_interval_max=9999,
                         twitch_interval_min=9999, twitch_interval_max=9999,
                         double_blink_chance=0.0, squint_chance=1.0,
                         squint_hold_min=5.0, squint_hold_max=5.0)
        monkeypatch.setattr(dm, "read_idle_conf", lambda: cfg)

        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)

        async def scenario():
            task = asyncio.get_event_loop().create_task(mgr._run_idle())
            # Long enough for the squint to land (a couple of 0.1s
            # eye:status polls after the 0.2s startup delay) but well short
            # of the 5s hold, so the cancel always lands mid-hold rather
            # than after an exit blink that was never going to fire anyway.
            await asyncio.sleep(0.6)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(scenario())

        assert "eye:squint:120" in esp.commands, (
            "squint should have landed before the cancel"
        )
        assert f"eye:blink:1:{cfg.blink_pwm}" not in esp.commands, (
            "the cancel landed mid-hold — the exit blink must not have run, "
            "otherwise this test isn't exercising the cancelled-mid-hold case"
        )
        assert "eye:open" in esp.commands, (
            "a squint cancelled mid-hold must still park the eyes open — "
            "the loop's finally block must re-reference even though the "
            "exit blink never ran"
        )
        assert esp.commands[-1] in ("eye:open", "eye:status"), (
            "eye:open (or the status poll that follows it) must be the "
            "last thing sent, proving the park happens on the way out"
        )


class TestEyeEndpoints:
    def _client_with_fake_mgr(self, monkeypatch):
        from fastapi.testclient import TestClient
        from nigel_api import main as main_module

        class FakeMgr:
            def __init__(self):
                self.calls = []

            async def open_eyes(self):
                self.calls.append("open")
                return IDLE_STATUS

        fake = FakeMgr()
        monkeypatch.setattr(main_module, "daemon_mgr", fake)
        return TestClient(main_module.app), fake

    def test_eyes_open_endpoint(self, monkeypatch):
        client, fake = self._client_with_fake_mgr(monkeypatch)
        resp = client.post("/nigel/eyes/open")
        assert resp.status_code == 200
        body = resp.json()
        assert body["pose"] == "open"
        assert body["status"].startswith("OK:")
        assert fake.calls == ["open"]


class TestSquint:
    def test_squint_eyes_sends_switch_referenced_squint(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        status = asyncio.run(mgr.squint_eyes())
        assert "eye:squint:120" in esp.commands
        assert status.startswith("OK:")

    def test_squint_eyes_primes_cap_when_unseen(self):
        esp = FakeEyeESP32(status_script=[UNSEEN_STATUS])
        mgr = DaemonManager(esp)
        asyncio.run(mgr.squint_eyes())
        assert esp.commands.index("eye:blink:1:180") < esp.commands.index("eye:squint:120")

    def test_squint_endpoint_delegates_and_reports_pose(self, monkeypatch):
        from fastapi.testclient import TestClient
        from nigel_api import main as main_module

        class FakeMgr:
            def __init__(self):
                self.calls = []

            async def squint_eyes(self, pwm=120):
                self.calls.append(pwm)
                return IDLE_STATUS

        fake = FakeMgr()
        monkeypatch.setattr(main_module, "daemon_mgr", fake)
        client = TestClient(main_module.app)
        resp = client.post("/nigel/eyes/squint")
        assert resp.status_code == 200
        body = resp.json()
        assert body["pose"] == "squint"
        assert fake.calls == [120]


class TestBlinkEyes:
    def test_blink_eyes_sends_counted_command_at_explicit_pwm(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        status = asyncio.run(mgr.blink_eyes(90, count=2))
        assert "eye:blink:2:90" in esp.commands
        assert esp.commands.index("eye:open") > esp.commands.index("eye:blink:2:90")
        assert status.startswith("OK:")

    def test_blink_endpoint_clamps_and_delegates(self, monkeypatch):
        from fastapi.testclient import TestClient
        from nigel_api import main as main_module

        class FakeMgr:
            def __init__(self):
                self.calls = []

            async def blink_eyes(self, pwm, count=1):
                self.calls.append((pwm, count))
                return IDLE_STATUS

        fake = FakeMgr()
        monkeypatch.setattr(main_module, "daemon_mgr", fake)
        client = TestClient(main_module.app)
        resp = client.post("/nigel/eyes/blink", json={"pwm": 300, "count": 9})
        assert resp.status_code == 200
        body = resp.json()
        assert body["blinked"] is True
        assert fake.calls == [(255, 5)]  # clamped


class TestLegacyBlindPathsAreGone:
    """The blind host-timed lid paths must stay gone.

    Each of these was a real motor2:backward run whose stop came from a host
    sleep. WiFi jitter is tens of ms against a ~150 ms lid cycle, so the lids
    landed wherever the timer happened to expire. See docs/EYE_PRIMITIVES.md.
    """

    def test_auto_test_blink_endpoint_is_removed(self):
        from fastapi.testclient import TestClient
        from nigel_api import main as main_module

        client = TestClient(main_module.app)
        resp = client.post("/nigel/auto/test-blink", json={"pwm": 190, "dur": 0.2})
        assert resp.status_code == 404

    def test_no_route_references_the_old_blink_test_path(self):
        from nigel_api import main as main_module

        paths = {getattr(r, "path", None) for r in main_module.app.routes}
        assert "/nigel/auto/test-blink" not in paths
        assert "/nigel/eyes/blink" in paths

    def test_thinking_gesture_uses_counted_primitive(self):
        """The ask pipeline's 'thinking' blink goes through blink_eyes().

        It used to send motor2:backward:190 + asyncio.sleep(0.2) + stop
        inline, which is the exact pattern the primitives replaced.
        """
        import inspect
        from nigel_api import main as main_module

        src = inspect.getsource(main_module.ask_with_alexa_tts)
        assert "blink_eyes" in src

    def test_api_module_sends_no_backward_lid_runs(self):
        """The grep gate from docs/EYE_PRIMITIVES.md, as a test.

        motor2 backward IS the lid direction — any send of it from the API is
        a lid movement outside the primitives. Comments are allowed to name it
        (the migration notes do); command strings are not.
        """
        import re
        from pathlib import Path
        from nigel_api import main as main_module

        src = Path(main_module.__file__).read_text()
        sends = re.findall(r'send_cmd\(\s*f?["\'][^"\']*motor2:backward', src)
        assert sends == []


class SquintCfg:
    """Only the fields the squint beat reads. Short holds keep tests fast."""
    blink_pwm = 150
    double_blink_chance = 0.0
    squint_pwm = 120
    squint_chance = 1.0
    squint_hold_min = 0.05
    squint_hold_max = 0.05


class TestHoldUnlessSpeech:
    def test_returns_true_when_quiet_for_the_whole_hold(self):
        mgr = DaemonManager(FakeEyeESP32())
        assert asyncio.run(mgr._hold_unless_speech(0.1)) is True

    def test_returns_false_immediately_when_speech_is_active(self, monkeypatch):
        from nigel_api import daemon_manager as dm

        monkeypatch.setattr(dm, "is_speaking", lambda: True)
        mgr = DaemonManager(FakeEyeESP32())
        assert asyncio.run(mgr._hold_unless_speech(5.0)) is False


class TestSquintBeat:
    def test_squint_then_hold_then_blink_out(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        asyncio.run(mgr._do_squint(SquintCfg()))

        assert "eye:squint:120" in esp.commands
        assert "eye:blink:1:150" in esp.commands
        # The exit blink comes after the squint, never before.
        assert esp.commands.index("eye:squint:120") < esp.commands.index("eye:blink:1:150")

    def test_beat_ends_parked_open(self):
        """_do_blink parks, so a squint beat always leaves a known pose."""
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        asyncio.run(mgr._do_squint(SquintCfg()))
        assert esp.commands[-1] in ("eye:open", "eye:status")
        assert "eye:open" in esp.commands

    def test_speech_mid_hold_skips_the_exit_blink(self, monkeypatch):
        """Speech must never be interrupted by the exit blink stealing motor2.

        The squint is soft, so leaving it standing is harmless — the next
        blink after speech clears it.
        """
        from nigel_api import daemon_manager as dm

        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)

        calls = {"n": 0}

        def fake_speaking():
            # Quiet for the squint itself, talking by the time the hold starts.
            calls["n"] += 1
            return calls["n"] > 1

        monkeypatch.setattr(dm, "is_speaking", fake_speaking)
        asyncio.run(mgr._do_squint(SquintCfg()))

        assert "eye:squint:120" in esp.commands
        assert "eye:blink:1:150" not in esp.commands

    def test_squint_beat_public_wrapper_uses_given_cfg(self):
        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)
        asyncio.run(mgr.squint_beat(SquintCfg()))
        assert "eye:squint:120" in esp.commands


class TestEyeBeat:
    """The two rolls are independent draws, not a partition of one.

    double_blink_chance is checked first so its already-tuned probability keeps
    its current meaning; squint_chance is then rolled on the remainder.
    """

    def _run_with_rolls(self, rolls, cfg, monkeypatch):
        from nigel_api import daemon_manager as dm

        seq = list(rolls)
        monkeypatch.setattr(dm.random, "random", lambda: seq.pop(0))
        monkeypatch.setattr(dm.random, "uniform", lambda a, b: a)
        esp = FakeEyeESP32()
        asyncio.run(DaemonManager(esp)._eye_beat(cfg))
        return esp.commands

    def test_low_first_roll_gives_a_double_blink(self, monkeypatch):
        cfg = SquintCfg()
        cfg.double_blink_chance = 0.5
        cmds = self._run_with_rolls([0.1], cfg, monkeypatch)
        assert len([c for c in cmds if c.startswith("eye:blink:1:")]) == 2
        assert not any(c.startswith("eye:squint") for c in cmds)

    def test_second_roll_under_squint_chance_gives_a_squint(self, monkeypatch):
        cfg = SquintCfg()
        cfg.double_blink_chance = 0.5
        cfg.squint_chance = 0.5
        cmds = self._run_with_rolls([0.9, 0.1], cfg, monkeypatch)
        assert "eye:squint:120" in cmds

    def test_both_rolls_high_gives_a_plain_blink(self, monkeypatch):
        cfg = SquintCfg()
        cfg.double_blink_chance = 0.5
        cfg.squint_chance = 0.5
        cmds = self._run_with_rolls([0.9, 0.9], cfg, monkeypatch)
        assert "eye:blink:1:150" in cmds
        assert not any(c.startswith("eye:squint") for c in cmds)
        assert len([c for c in cmds if c.startswith("eye:blink:1:")]) == 1

    def test_zero_squint_chance_never_squints(self, monkeypatch):
        cfg = SquintCfg()
        cfg.double_blink_chance = 0.0
        cfg.squint_chance = 0.0
        cmds = self._run_with_rolls([0.99, 0.99], cfg, monkeypatch)
        assert not any(c.startswith("eye:squint") for c in cmds)

    def test_auto_pass_through_wrappers_are_gone(self):
        """_eye_beat serves the schema directly — the wrappers added nothing."""
        assert not hasattr(DaemonManager, "_do_blink_auto")
        assert not hasattr(DaemonManager, "_do_double_blink_auto")


class TestIdleLoopReschedulesFromBeatEnd:
    """Regression: `next_blink` must be computed from the clock AFTER the
    beat returns, not the stale timestamp captured before it started.

    Fix-round-1 finding: `_run_idle` captured `now` once at the top of the
    loop iteration, used it to decide whether to fire, then reused that same
    stale `now` to compute `next_blink` even after `_eye_beat` (which can run
    for seconds when it rolls a squint) returned. That silently subtracted
    the beat's own duration from the configured interval. The fix re-reads
    the clock after the beat completes.

    This is real wall-clock timing, not mocked — asyncio's own event-loop
    time can't be faked without also breaking the real sleeps the loop and
    `_hold_unless_speech` depend on for correctness. The hold (1.0s) and
    blink interval (1.0s) below are chosen so the pre-beat-vs-post-beat
    reschedule difference (~D=1.3s of separation) dwarfs the ~0.2-0.4s of
    loop-tick granularity noise, so this stays robust under normal
    scheduling jitter. See the arithmetic in the assertion comment below.
    """

    def test_gap_between_squint_beats_reflects_post_beat_reschedule(self, monkeypatch):
        import time
        from nigel_api import daemon_manager as dm
        from nigel_api.config import IdleConfig

        class TimestampedESP32(FakeEyeESP32):
            """Records a monotonic timestamp each time a squint is sent."""

            def __init__(self):
                super().__init__()
                self.squint_times = []

            async def send_cmd(self, cmd):
                if cmd.startswith("eye:squint"):
                    self.squint_times.append(time.monotonic())
                return await super().send_cmd(cmd)

        cfg = IdleConfig(
            blink_interval_min=1, blink_interval_max=1,
            body_interval_min=9999, body_interval_max=9999,
            twitch_interval_min=9999, twitch_interval_max=9999,
            double_blink_chance=0.0,
            squint_chance=1.0,
            squint_hold_min=1.0, squint_hold_max=1.0,
        )
        monkeypatch.setattr(dm, "read_idle_conf", lambda: cfg)

        esp = TimestampedESP32()
        mgr = DaemonManager(esp)

        async def scenario():
            task = asyncio.get_event_loop().create_task(mgr._run_idle())
            # Poll until two full squint beats have landed rather than
            # sleeping a fixed window: ~1.2s to the first beat, ~1.3s beat
            # duration (squint-wait + 1.0s hold + exit-blink), then a real
            # ~1.0s interval before the second beat completes under the fix
            # puts the second beat around ~3.6-3.9s in. A fixed sleep(4.3)
            # left only ~0.4-0.7s of slack, and load pushes directly against
            # that margin. The 10s deadline here is generous headroom, not a
            # timing assumption — the loop exits the moment two beats show
            # up, so a quiet machine finishes in ~3.7s either way.
            deadline = asyncio.get_event_loop().time() + 10
            while (len(esp.squint_times) < 2
                   and asyncio.get_event_loop().time() < deadline):
                await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(scenario())

        assert len(esp.squint_times) >= 2, (
            f"expected at least 2 squint beats within the poll deadline, "
            f"got {esp.squint_times}"
        )
        gap = esp.squint_times[1] - esp.squint_times[0]
        # Beat duration D ~= 1.3s (0.1s squint-wait-idle + 1.0s hold +
        # 0.2s exit-blink-and-park). With the bug, next_blink is computed
        # from the pre-beat timestamp, so the gap between successive beat
        # starts collapses to roughly D + one loop tick (~0.4s) =~ 1.7s —
        # the 1.0s interval measured from before the beat started has
        # already elapsed by the time the beat finishes. Fixed, the gap is
        # D + the full 1.0s interval + a bit of loop-tick rounding =~ 2.4s.
        # 2.0s sits clearly between the two, with margin on both sides.
        assert gap >= 2.0, (
            f"squint beats only {gap:.2f}s apart — looks like next_blink "
            f"was rescheduled from the pre-beat clock, not the post-beat one"
        )


class TestReactionSquints:
    def test_annoying_entry_glares_before_the_first_beat(self, monkeypatch):
        """One unconditional squint as the mode kicks in — the bird
        registering that it has been provoked.

        Driven behaviourally: start the real loop, let it get past its entry
        block, then cancel. The routine call is stubbed because it shells out
        to audio; everything else is the real thing.

        The squawk-loop stub marks is_speaking() true the instant it is
        allowed to run and holds it there — mimicking real audio playback
        starting immediately. Task creation in asyncio only schedules a
        coroutine; it does not run until the caller yields, so this alone
        does not pin ordering. What does: `await self._do_squint(cfg)` does
        not return control to `_run_annoying` until the whole squint beat
        (squint, hold, exit blink) has completed. So with the glare correctly
        placed before `audio_task = asyncio.create_task(...)`, the squawk
        stub cannot exist — let alone run — until after the beat is done,
        and the exit blink completes cleanly. If the glare were moved after
        the task is created, the squawk stub gets its first turn during the
        squint's own status poll (the first real await in the beat), marks
        is_speaking() true before the hold ever checks it, and
        _hold_unless_speech aborts the exit blink on the spot — so the exit
        blink's command would be missing. That is the regression this test
        is built to catch; see the report for confirmation it was observed
        failing with the glare moved.
        """
        from nigel_api import daemon_manager as dm
        from nigel_api.config import AnnoyingConfig
        from nigel_api.speech_state import speaking

        # A real AnnoyingConfig, not SquintCfg — _run_annoying reads a dozen
        # body/burst fields that a stub would not have. Intervals pushed out so
        # the loop's own scheduled beats cannot fire inside the test window.
        fast = AnnoyingConfig(
            squint_hold_min=0.05, squint_hold_max=0.05,
            blink_interval_min=999, blink_interval_max=999,
            body_interval_min=999, body_interval_max=999,
            audio_interval_min=999, audio_interval_max=999,
        )
        monkeypatch.setattr(dm, "read_annoying_conf", lambda: fast)

        async def _speaks_immediately(self, cfg):
            with speaking():
                await asyncio.sleep(3600)

        monkeypatch.setattr(dm.DaemonManager, "_squawk_loop", _speaks_immediately)

        esp = FakeEyeESP32()
        mgr = DaemonManager(esp)

        async def run_briefly():
            task = asyncio.create_task(mgr._run_annoying())
            # Poll until the glare's exit blink has landed rather than
            # sleeping a fixed window: the whole beat takes ~0.35s of real
            # polling (squint-wait-idle + 0.05s hold + exit-blink-and-park),
            # so a fixed sleep(0.6) left only ~0.25s of slack that load
            # pushes directly against. 5s is generous headroom, not a timing
            # assumption — this exits the moment the blink command shows up.
            deadline = asyncio.get_event_loop().time() + 5
            while (f"eye:blink:1:{fast.blink_pwm}" not in esp.commands
                   and asyncio.get_event_loop().time() < deadline):
                await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(run_briefly())

        assert "eye:squint:120" in esp.commands, (
            "annoying mode must glare on entry"
        )
        assert f"eye:blink:1:{fast.blink_pwm}" in esp.commands, (
            "the glare's exit blink must complete before the squawk task "
            "can mark is_speaking() true — if the glare were scheduled "
            "after the squawk task is created, the hold would see speech "
            "already active and abandon the exit blink"
        )

    def test_after_routine_squint_is_chance_gated(self):
        import inspect
        from nigel_api import daemon_manager as dm

        src = inspect.getsource(dm.DaemonManager._run_auto)
        assert "squint_after_routine_chance" in src
        # Must come after the routine has actually played.
        assert src.index('routines.call(chosen)') < src.index("squint_after_routine_chance")
        # And after the pre-speech warmup animation has been torn down — not
        # while it might still be running. A squint that lands between
        # routines.call(chosen) and the warmup cancel block would still
        # satisfy the assertion above while squinting over a live body
        # animation, which is the ordering bug this test exists to catch.
        assert src.index("await warmup") < src.index("squint_after_routine_chance")

    def _ask_with_roll(self, roll, monkeypatch):
        """Drive /nigel/ask's handler with a fixed random() roll and report
        how many times the post-answer squint actually ran.

        The squint now fires detached (main.py's `_fire_and_forget`), so the
        ask response returns without waiting on it — that's the whole point
        of the fix (a squint's 1.5-4.5s hold used to leave the dashboard's
        Ask button disabled long after Nigel had finished speaking). Reading
        `fake.beats` the instant `client.post()` returns would race that
        detached task and could pass or fail depending on scheduling luck —
        exactly the "test that cannot fail" this must not become.

        Going through TestClient's HTTP layer would make that race worse,
        not better: a bare `TestClient(app)` call opens a fresh portal per
        request and tears it down — cancelling whatever is still pending on
        it — the instant the response is returned (verified empirically: a
        background task scheduled inside the handler never completes even
        after a real-time sleep once `client.post()` has returned). Keeping
        the portal alive with `with TestClient(app) as client:` avoids that,
        but then triggers the app's real startup/shutdown lifespan, which
        expects the real `daemon_mgr` (`daemon_mgr.routines.register(...)`
        et al) and breaks against this minimal FakeMgr.

        So this calls the route coroutine directly instead: the exact same
        code `POST /nigel/ask` runs, but it and the poll below share one
        `asyncio.run()` event loop for the whole scenario, so the detached
        task is guaranteed a chance to finish before we read `fake.beats`.
        """
        from nigel_api import main as main_module

        class FakeMgr:
            def __init__(self):
                self.beats = 0

            async def pause_idle(self):
                pass

            async def resume_idle(self):
                pass

            async def squint_beat(self, cfg=None):
                self.beats += 1

        fake = FakeMgr()
        monkeypatch.setattr(main_module, "daemon_mgr", fake)
        monkeypatch.setattr(main_module.random, "random", lambda: roll)

        async def fake_pipeline(question, esp32):
            return {"response": "mm.", "duration_ms": 1.0, "model": "ask-bird"}

        monkeypatch.setattr(main_module, "ask_pipeline", fake_pipeline)

        # main_module.mode_mgr is the real, module-global ModeManager
        # singleton (not dependency-injected) — its touch() writes a live
        # timestamp to the real ~/.nigel_cache/mode_last_activity. This
        # calls main_module.ask() directly rather than through TestClient
        # (see the docstring above), so stub it here too.
        async def fake_touch():
            return None
        monkeypatch.setattr(main_module.mode_mgr, "touch", fake_touch)

        async def scenario():
            req = main_module.AskRequest(question="what is a mai tai")
            result = await main_module.ask(req)
            assert result["response"] == "mm."

            # The squint (if the roll succeeded) is a detached task at this
            # point. Poll for it to actually finish, with a generous
            # deadline, rather than reading fake.beats immediately.
            loop = asyncio.get_event_loop()
            deadline = loop.time() + 2.0
            while main_module._background_tasks and loop.time() < deadline:
                await asyncio.sleep(0.01)

        asyncio.run(scenario())
        return fake.beats

    def test_ask_endpoint_squints_after_the_answer(self, monkeypatch):
        assert self._ask_with_roll(0.0, monkeypatch) == 1

    def test_ask_endpoint_skips_squint_when_the_roll_fails(self, monkeypatch):
        assert self._ask_with_roll(0.99, monkeypatch) == 0


class TestInSpeechBlinkRunner:
    """The runner fires counted blinks at scheduled offsets.

    Fire-and-forget by design: no status polling. A poll would serialise
    against the next gap, and the firmware stops the motor itself regardless.
    """

    def test_fires_one_counted_blink_per_offset(self):
        from nigel_api.audio import _run_blink_schedule

        esp = FakeEyeESP32()
        asyncio.run(_run_blink_schedule(esp, [0.02, 0.05], pwm=150, lead_s=0.0))
        assert esp.commands == ["eye:blink:1:150", "eye:blink:1:150"]

    def test_empty_schedule_sends_nothing(self):
        from nigel_api.audio import _run_blink_schedule

        esp = FakeEyeESP32()
        asyncio.run(_run_blink_schedule(esp, [], pwm=150, lead_s=0.0))
        assert esp.commands == []

    def test_a_failing_send_does_not_abort_the_rest(self):
        """One refused blink must not silence the remaining schedule."""
        from nigel_api.audio import _run_blink_schedule

        class FlakyESP32(FakeEyeESP32):
            async def send_cmd(self, cmd):
                self.commands.append(cmd)
                if len(self.commands) == 1:
                    raise ConnectionError("boom")
                return "OK: ack"

        esp = FlakyESP32()
        asyncio.run(_run_blink_schedule(esp, [0.02, 0.04, 0.06],
                                        pwm=150, lead_s=0.0))
        assert len(esp.commands) == 3

    def test_cancellation_stops_the_schedule(self):
        from nigel_api.audio import _run_blink_schedule

        esp = FakeEyeESP32()

        async def scenario():
            task = asyncio.create_task(
                _run_blink_schedule(esp, [0.05, 5.0], pwm=150, lead_s=0.0))
            await asyncio.sleep(0.2)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(scenario())
        assert esp.commands == ["eye:blink:1:150"]   # the 5.0s one never ran

    def test_runner_takes_the_per_command_connection_not_the_socket(self):
        """Guards the constraint in audio.py:523-526 — two tasks writing to
        the persistent beak socket interleave and the line-framed reader hands
        replies to the wrong caller."""
        import inspect
        from nigel_api import audio

        src = inspect.getsource(audio._play_wav_inner)
        # find the line that launches the blink task
        launch = [l for l in src.splitlines() if "_run_blink_schedule" in l]
        assert launch, "blink task is never launched"
        assert not any("conn" in l for l in launch), (
            "blink runner must receive esp32, not the persistent conn")


class TestInSpeechBlinkWiring:
    def test_disabled_switch_plans_nothing(self, monkeypatch):
        """blink_in_speech=False must restore exactly the old behaviour."""
        from nigel_api import audio
        from nigel_api.config import NigelConfig

        cfg = NigelConfig(blink_in_speech=False)
        monkeypatch.setattr(audio, "read_nigel_conf", lambda: cfg)
        # A states list that WOULD yield blinks if enabled.
        states = [True] * 20 + [False] * 20 + [True] * 20
        assert audio._plan_in_speech_blinks(states, cfg) == []

    def test_enabled_switch_plans_from_config(self, monkeypatch):
        from nigel_api import audio
        from nigel_api.config import NigelConfig

        cfg = NigelConfig(blink_in_speech=True, blink_in_speech_chance=1.0)
        states = [True] * 20 + [False] * 20 + [True] * 20
        assert audio._plan_in_speech_blinks(states, cfg) == [1.5]
