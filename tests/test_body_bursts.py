"""Tests for the daemon's body-burst paths.

`oscillate` and `flourish_burst` had no tests at all, which is how one defect came
to live in three places at once: both of them and `plan_gesture` reused the
outbound stroke length for the backward return leg. Backward crosses the window
more slowly, so every cycle came up short and the stroke walked forward —
measured +0.056 phase over six flaps at PWM 100, most of the 0.08-wide window.

The return multiplier is MEASURED per gesture, and these tests hold it to that.
The first attempt derived it from the revolution period instead and measured
worse than the bug (-0.090 phase), so `test_return_multiplier_is_not_the_period_ratio`
exists to stop that from coming back.

The bursts send over a persistent socket, so the fake records commands from
both that path and the plain one. Every assertion is about the RATIO between
the two legs, never wall-clock.
"""

import asyncio

import pytest

from nigel_api import bodycam, daemon_manager
from nigel_api.daemon_manager import DaemonManager


class FakeConn:
    def __init__(self, log):
        self.log = log

    async def send_cmd(self, cmd):
        self.log.append(cmd)


class FakePersistent:
    def __init__(self, log):
        self.log = log

    async def __aenter__(self):
        return FakeConn(self.log)

    async def __aexit__(self, *exc):
        return False


class FakeEsp32:
    """Records every command and answers body:odo as a homed, parked cam."""

    def __init__(self):
        self.log = []

    async def send_cmd(self, cmd):
        self.log.append(cmd)
        if cmd == "body:odo":
            return ("OK: index=5 since_index_ms=100 fwd_ms=0 bwd_ms=0 m1=stop "
                    "pwm=0 homing=no home_result=found home_ms=6100 timed_run=no")
        return "OK"

    def persistent(self):
        return FakePersistent(self.log)


def runs(log):
    """(direction, ms) for each body:run, in order."""
    out = []
    for c in log:
        if c.startswith("body:run:"):
            _, _, direction, _pwm, ms = c.split(":")
            out.append((direction, int(ms)))
    return out


def net_phase(pairs, pwm, scale=1.0):
    """Where the cam ends up, in revolutions, after the given runs."""
    net = 0.0
    for direction, ms in pairs:
        travel = ms / 1000 / bodycam.period_for(direction, pwm, scale)
        net += travel if direction == "forward" else -travel
    return net


@pytest.fixture(autouse=True)
def no_real_sleeping(monkeypatch):
    """A burst sleeps for the length of every stroke it commands.

    Left alone, this file would spend nearly a minute of wall-clock asleep —
    six flaps at PWM 100 is 8 seconds on its own. The assertions are all about
    the RATIO between the two legs, so the delays carry no information.
    """
    async def instant(_seconds):
        return None

    monkeypatch.setattr(daemon_manager.asyncio, "sleep", instant)


@pytest.fixture
def mgr():
    esp = FakeEsp32()
    return DaemonManager(esp), esp


class TestReturnStrokeIsTimedBackward:
    """The return leg must be timed in ITS OWN direction, not the outbound's."""

    @pytest.mark.parametrize("pwm", sorted(bodycam.GESTURE_RETURN_RATIO.get("flourish", {})))
    def test_flourish_burst_uses_the_measured_return_ratio(self, mgr, pwm):
        m, esp = mgr
        asyncio.run(m.flourish_burst(repeats=3, pwm=pwm))
        pairs = runs(esp.log)
        fwd = [ms for d, ms in pairs if d == "forward"]
        back = [ms for d, ms in pairs if d == "backward"]
        assert len(back) == 3
        assert back[0] / fwd[-1] == pytest.approx(
            bodycam.return_ratio("flourish", pwm), rel=0.01)

    def test_return_multiplier_is_not_the_period_ratio(self, mgr):
        """The refuted approach, pinned so it cannot quietly return.

        Timing the return leg by BACKWARD_RATIO over-returned by 0.090 phase
        across six flaps at PWM 100 — worse than the equal-legs bug it was
        meant to fix. The window is not a revolution.
        """
        m, esp = mgr
        asyncio.run(m.flourish_burst(repeats=2, pwm=100))
        pairs = runs(esp.log)
        got = [ms for d, ms in pairs if d == "backward"][0] / \
              [ms for d, ms in pairs if d == "forward"][-1]
        period_ratio = (bodycam.period_for("backward", 100)
                        / bodycam.period_for("forward", 100))
        assert got != pytest.approx(period_ratio, rel=0.01)

    def test_uncalibrated_gesture_falls_back_to_equal_legs(self, mgr):
        """Never extrapolate the multiplier. Equal legs drifts, but by a known
        amount; the period-derived guess measured worse."""
        assert bodycam.return_ratio("no_such_gesture", 150) == 1.0

    def test_oscillate_defaults_to_equal_legs_but_accepts_a_measured_ratio(self, mgr):
        m, esp = mgr
        asyncio.run(m.oscillate(lo=0.04, hi=0.12, repeats=2, pwm=150,
                                label="test"))
        pairs = runs(esp.log)
        fwd = [ms for d, ms in pairs if d == "forward"][-1]
        assert [ms for d, ms in pairs if d == "backward"][0] == fwd

        esp2 = FakeEsp32()
        asyncio.run(DaemonManager(esp2).oscillate(
            lo=0.04, hi=0.12, repeats=2, pwm=150, label="test",
            return_ratio=1.05))
        pairs2 = runs(esp2.log)
        assert ([ms for d, ms in pairs2 if d == "backward"][0]
                / [ms for d, ms in pairs2 if d == "forward"][-1]
                == pytest.approx(1.05, rel=0.01))

    def test_reported_max_rate_counts_both_legs(self, mgr):
        """A cycle is out AND back, and those now differ in length. Deriving
        the ceiling from the forward stroke alone overstates it."""
        m, esp = mgr
        got = asyncio.run(m.oscillate(lo=0.04, hi=0.12, repeats=2, pwm=150,
                                      label="test", return_ratio=1.05))
        assert got["return_stroke_ms"] > got["stroke_ms"]
        assert got["mechanical_max_hz"] == round(
            1000 / (got["stroke_ms"] + got["return_stroke_ms"]), 2)


class TestSessionScaleReachesBothLegs:
    def test_a_fast_bird_shortens_the_return_stroke_too(self, mgr):
        """The scale is measured by homing, which only runs forward. Because
        backward is derived from forward it still gets the correction — a
        stored backward period would not have."""
        # Every argument pinned, span included: the flourish randomises stroke
        # width too, and an unpinned comparison would measure the dice.
        m, esp = mgr
        m._period_scale = 0.9
        asyncio.run(m.flourish_burst(repeats=2, pwm=150, span=0.08))
        scaled_back = [ms for d, ms in runs(esp.log) if d == "backward"][0]

        plain_esp = FakeEsp32()
        asyncio.run(DaemonManager(plain_esp).flourish_burst(repeats=2, pwm=150,
                                                        span=0.08))
        plain_back = [ms for d, ms in runs(plain_esp.log) if d == "backward"][0]

        assert scaled_back / plain_back == pytest.approx(0.9, rel=0.01)


class TestRandomisedFlourish:
    """Repeated body motion is a randomised flourish, not a countable flap.

    The cam moves the wings 14% of span at the very peak (§6a) while the same
    rotation drives body tilt and head, so every traversal reads as small wing
    movement plus head nods — confirmed by eye 2026-08-01 across three
    different traversals. Nothing here is calibrated because nothing here is
    visible: precision buys no appearance, and variety does.
    """

    def test_unspecified_burst_varies_speed_count_and_width(self):
        seen_pwm, seen_repeats, seen_span = set(), set(), set()
        for _ in range(40):
            esp = FakeEsp32()
            asyncio.run(DaemonManager(esp).flourish_burst())
            body = [c for c in esp.log if c.startswith("body:run:")]
            pwm = int(body[0].split(":")[3])
            seen_pwm.add(pwm)
            seen_repeats.add(len([d for d, _ in runs(esp.log) if d == "backward"]))
            seen_span.add(int(body[-1].rsplit(":", 1)[1]))
            assert bodycam.FLOURISH_PWM[0] <= pwm <= bodycam.FLOURISH_PWM[1]
        assert len(seen_pwm) > 1 and len(seen_repeats) > 1 and len(seen_span) > 1

    def test_repeat_count_stays_in_band_and_never_zero(self):
        """Whether to move at all is the scheduler's call, not the gesture's —
        a gesture that silently does nothing is only hard to debug."""
        for _ in range(40):
            esp = FakeEsp32()
            asyncio.run(DaemonManager(esp).flourish_burst())
            fwd = len([d for d, _ in runs(esp.log) if d == "forward"])
            # one lead-in commute plus one forward stroke per repeat
            assert bodycam.FLOURISH_REPEATS[0] <= fwd - 1 <= bodycam.FLOURISH_REPEATS[1]

    def test_explicit_arguments_are_honoured(self, mgr):
        """A fully-specified call must be reproducible — nothing left to dice."""
        m, esp = mgr
        asyncio.run(m.flourish_burst(repeats=3, pwm=140, span=0.08))
        first = runs(esp.log)
        pwms = {int(c.split(":")[3]) for c in esp.log if c.startswith("body:run:")}
        assert pwms == {140}
        assert len([d for d, _ in first if d == "backward"]) == 3

        esp2 = FakeEsp32()
        asyncio.run(DaemonManager(esp2).flourish_burst(repeats=3, pwm=140, span=0.08))
        assert runs(esp2.log) == first
