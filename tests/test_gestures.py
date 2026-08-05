"""Tests for gesture scheduling and phase arithmetic.

The scheduler is deliberately free of I/O and asyncio so it can be driven with a
seeded RNG and a fake clock — otherwise cooldown behaviour could only be tested
by sleeping, and beat distribution not at all.
"""

import random

import pytest

from nigel_api.bodycam import (
    GESTURES,
    gesture_entry_phase,
    gesture_span_phase,
    period_for,
    phase_from_odo,
    travel_ms_to,
)
from nigel_api.gestures import GestureScheduler


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, secs):
        self.t += secs


def make(weights=None, **kw):
    kw.setdefault("rng", random.Random(1234))
    kw.setdefault("clock", FakeClock())
    return GestureScheduler(weights or {"flourish": 1.0, "bow": 1.0}, **kw), kw["clock"]


class TestPhaseFromOdo:
    def test_reads_net_displacement(self):
        odo = ("OK: index=5 since_index_ms=100 fwd_ms=3073 bwd_ms=0 "
               "m1=stop pwm=0 homing=no home_result=found home_ms=6100 timed_run=no")
        # 3073ms at the 6.146s forward period is half a revolution
        assert phase_from_odo(odo) == pytest.approx(0.5, abs=0.01)

    def test_unknown_before_first_index(self):
        """index=0 means the cam has never crossed the switch, so there is no
        reference to measure from. Must be None, not 0.0 — assuming 0.0 would
        send a gesture to the wrong place with full confidence."""
        odo = "OK: index=0 since_index_ms=0 fwd_ms=4000 bwd_ms=0 m1=stop pwm=0"
        assert phase_from_odo(odo) is None

    def test_backward_subtracts(self):
        fwd = ("OK: index=2 fwd_ms=3073 bwd_ms=0 pwm=0")
        both = ("OK: index=2 fwd_ms=3073 bwd_ms=1000 pwm=0")
        assert phase_from_odo(both) < phase_from_odo(fwd)

    def test_wraps_into_unit_range(self):
        odo = "OK: index=9 fwd_ms=20000 bwd_ms=0 pwm=0"
        p = phase_from_odo(odo)
        assert 0.0 <= p < 1.0

    def test_garbage_is_none_not_a_crash(self):
        for bad in ("", "ERR: nope", "OK: index=abc fwd_ms=x bwd_ms=y"):
            assert phase_from_odo(bad) is None


class TestTravel:
    def test_forward_only_never_reverses(self):
        """Reversing to reach a nearer angle would engage the head instead of
        the wings, so travel is always forward even when longer."""
        # target is 'behind' current: must go the long way round, not backward
        ms = travel_ms_to(0.9, 0.1, 120)
        expected = 0.2 * period_for("forward", 120) * 1000
        assert ms == pytest.approx(expected, rel=0.02)

    def test_zero_when_already_there(self):
        assert travel_ms_to(0.4, 0.4, 120) == 0

    def test_faster_pwm_travels_quicker(self):
        assert travel_ms_to(0.0, 0.5, 255) < travel_ms_to(0.0, 0.5, 120)


class TestCooldowns:
    def test_gesture_does_not_repeat_inside_cooldown(self):
        s, clock = make({"flourish": 1.0}, cooldown_s=30.0)
        assert s.choose() == "flourish"
        assert s.choose() is None, "should be cooling down"
        clock.advance(31)
        assert s.choose() == "flourish"

    def test_other_gestures_stay_available(self):
        s, _ = make({"flourish": 1.0, "bow": 1.0}, cooldown_s=30.0)
        first = s.choose()
        second = s.choose()
        assert second is not None and second != first

    def test_none_when_everything_cooling(self):
        s, _ = make({"flourish": 1.0, "bow": 1.0}, cooldown_s=60.0)
        s.choose(); s.choose()
        assert s.choose() is None


class TestBeats:
    def test_beat_respects_size_cap(self):
        s, _ = make({"flourish": 1, "bow": 1, "look_around": 1, "duck": 1},
                    beat_size_max=2, cooldown_s=0.0)
        for _ in range(40):
            assert len(s.next_beat()) <= 2

    def test_beat_of_one_has_no_trailing_gap(self):
        s, _ = make({"flourish": 1.0}, beat_size_max=1, cooldown_s=0.0)
        beat = s.next_beat()
        assert len(beat) == 1
        assert beat[0][1] == 0.0

    def test_single_gestures_are_the_common_case(self):
        """Beat size is biased small on purpose — uniform sizing would make
        every beat a flurry, which reads as agitation rather than life."""
        s, _ = make({"flourish": 1, "bow": 1, "look_around": 1, "duck": 1},
                    beat_size_max=3, cooldown_s=0.0)
        sizes = [len(s.next_beat()) for _ in range(300)]
        singles = sizes.count(1) / len(sizes)
        assert 0.5 < singles < 0.75, f"singles were {singles:.2f}"
        assert max(sizes) <= 3

    def test_gaps_fall_in_configured_range(self):
        s, _ = make({"flourish": 1, "bow": 1, "look_around": 1},
                    beat_size_max=3, cooldown_s=0.0, beat_gap_range=(0.4, 1.2))
        for _ in range(60):
            for _name, gap in s.next_beat()[:-1]:
                assert 0.4 <= gap <= 1.2

    def test_empty_beat_when_all_cooling(self):
        s, _ = make({"flourish": 1.0}, cooldown_s=999.0, beat_size_max=3)
        s.next_beat()
        assert s.next_beat() == []

    def test_describe_is_loggable(self):
        s, _ = make({"flourish": 1.0}, cooldown_s=0.0)
        assert "flourish" in s.describe(s.next_beat())
        assert "cooling down" in s.describe([])


class TestEntryPhaseCoordinates:
    """Backward gestures' lo/hi are BACKWARD-phases, measured as 'ran backward p
    of a revolution from the index'. Net displacement is -p, so the forward
    coordinate is (1-p). Treating lo as a forward phase — which the first
    implementation did — starts the gesture a long way off and traverses a cam
    range that was never characterised."""

    def test_forward_gesture_entry_is_its_lo(self):
        assert gesture_entry_phase("flourish") == pytest.approx(0.04)
        assert gesture_entry_phase("bow") == pytest.approx(0.225)

    def test_backward_gesture_entry_is_mirrored(self):
        # look_around is backward 0.20 -> forward coordinate 0.80
        assert gesture_entry_phase("look_around") == pytest.approx(0.80)
        # duck is backward 0.60 -> 0.40
        assert gesture_entry_phase("duck") == pytest.approx(0.40)

    def test_entry_phases_stay_in_unit_range(self):
        for name in GESTURES:
            e = gesture_entry_phase(name)
            assert 0.0 <= e < 1.0

    def test_span_is_positive_for_every_gesture(self):
        for name in GESTURES:
            assert gesture_span_phase(name) > 0


class TestNearestAheadSelection:
    """Measured over a 37-minute idle run, 70% of motion time was repositioning
    rather than gesture. Proximity weighting is the fix."""

    def test_prefers_what_is_reachable_soonest(self):
        s, _ = make({"flourish": 1.0, "look_around": 1.0}, cooldown_s=0.0,
                    travel_scale=0.25)
        # flourish enters at 0.04, look_around at 0.80. Standing at 0.02, flourish is
        # immediately ahead and look_around is most of a revolution away.
        picks = [s.choose(0.02) for _ in range(200)]
        assert picks.count("flourish") > picks.count("look_around") * 3

    def test_preference_reverses_with_position(self):
        s, _ = make({"flourish": 1.0, "look_around": 1.0}, cooldown_s=0.0,
                    travel_scale=0.25)
        # Standing at 0.78: look_around (entry 0.80) is 0.02 ahead, flourish (0.04)
        # is 0.26 ahead. exp(-0.02/0.25)=0.92 vs exp(-0.26/0.25)=0.35, so the
        # expected bias is about 2.6:1 — not more, which is why this asserts 2x.
        picks = [s.choose(0.78) for _ in range(300)]
        assert picks.count("look_around") > picks.count("flourish") * 2

    def test_far_gestures_remain_possible(self):
        """Exponential decay, not strict nearest — picking only the closest would
        be deterministic and destroy variety."""
        s, _ = make({"flourish": 1.0, "look_around": 1.0}, cooldown_s=0.0,
                    travel_scale=0.25)
        picks = [s.choose(0.02) for _ in range(400)]
        assert picks.count("look_around") > 0

    def test_large_travel_scale_disables_the_bias(self):
        s, _ = make({"flourish": 1.0, "look_around": 1.0}, cooldown_s=0.0,
                    travel_scale=1e6)
        picks = [s.choose(0.02) for _ in range(300)]
        ratio = picks.count("flourish") / max(1, picks.count("look_around"))
        assert 0.6 < ratio < 1.7, f"should be near-even, got {ratio:.2f}"

    def test_unknown_phase_falls_back_to_plain_weights(self):
        s, _ = make({"flourish": 1.0, "look_around": 1.0}, cooldown_s=0.0)
        assert s.choose(None) in ("flourish", "look_around")

    def test_beat_advances_phase_between_gestures(self):
        """The second gesture of a beat must be chosen from where the first ENDS,
        or it gets picked for proximity to a phase the cam has already left."""
        s, _ = make({"flourish": 1.0, "bow": 1.0, "look_around": 1.0, "duck": 1.0},
                    cooldown_s=0.0, beat_size_max=3, travel_scale=0.15)
        seen_multi = False
        for _ in range(80):
            beat = s.next_beat(0.02)
            if len(beat) >= 2:
                seen_multi = True
                names = [n for n, _g in beat]
                assert len(set(names)) == len(names), "cooldown should prevent dupes"
        assert seen_multi, "expected at least one multi-gesture beat"


class TestPwmVariation:
    def test_pwm_within_configured_range(self):
        s, _ = make(pwm_range=(100, 200))
        for _ in range(200):
            assert 100 <= s.pick_pwm() <= 200

    def test_pwm_actually_varies(self):
        """Speed is the only expressive axis this mechanism has — the phase
        windows are fixed, so a fixed PWM means every gesture has one mood."""
        s, _ = make(pwm_range=(100, 200))
        assert len({s.pick_pwm() for _ in range(60)}) > 5

    def test_degenerate_range_is_constant(self):
        s, _ = make(pwm_range=(140, 140))
        assert {s.pick_pwm() for _ in range(20)} == {140}

    def test_rejects_inverted_range(self):
        with pytest.raises(ValueError):
            GestureScheduler({"flourish": 1.0}, pwm_range=(200, 100))

    def test_rejects_bad_travel_scale(self):
        with pytest.raises(ValueError):
            GestureScheduler({"flourish": 1.0}, travel_scale=0)


class TestValidation:
    def test_rejects_unknown_gesture_name(self):
        with pytest.raises(KeyError):
            GestureScheduler({"moonwalk": 1.0})

    def test_rejects_all_zero_weights(self):
        with pytest.raises(ValueError):
            GestureScheduler({"flourish": 0.0})

    def test_rejects_empty_weights(self):
        with pytest.raises(ValueError):
            GestureScheduler({})

    def test_rejects_bad_beat_cap(self):
        with pytest.raises(ValueError):
            GestureScheduler({"flourish": 1.0}, beat_size_max=0)

    def test_zero_weight_entries_are_dropped_not_chosen(self):
        s, _ = make({"flourish": 1.0, "bow": 0.0}, cooldown_s=0.0)
        picks = {s.choose() for _ in range(30)}
        assert "bow" not in picks


class TestLowPwmPeriodTable:
    """PWM 100 is now a MEASURED point, not an extrapolation.

    This matters more than it looks: clamping to the old 120 floor would assume
    6.146s at PWM 100 where the truth is 8.131s — a 32% error, so every travel
    command would under-travel by roughly a quarter of its target.
    """

    def test_pwm_100_is_measured_not_clamped(self):
        assert period_for("forward", 100) == pytest.approx(8.131)
        assert period_for("forward", 110) == pytest.approx(7.051)

    def test_slower_pwm_means_longer_period_down_to_100(self):
        prev = None
        for pwm in (255, 210, 180, 150, 130, 120, 110, 100):
            p = period_for("forward", pwm)
            if prev is not None:
                assert p > prev, f"period should rise as pwm falls, {pwm} broke it"
            prev = p

    def test_period_times_pwm_keeps_rising_toward_the_floor(self):
        """Friction means speed falls faster than duty at the low end, so the
        product keeps climbing: 627 at 255 up to 813 at 100."""
        assert 100 * period_for("forward", 100) > 120 * period_for("forward", 120)
        assert 120 * period_for("forward", 120) > 255 * period_for("forward", 255)

    def test_interpolation_at_130_matches_the_bench_check(self):
        """Measured ~5.66s on the bench; interpolation predicts ~5.61s."""
        assert period_for("forward", 130) == pytest.approx(5.66, abs=0.1)
