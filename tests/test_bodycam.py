"""Tests for the body-cam pose/gesture vocabulary.

Per docs/GIT_WORKFLOW.md a new module wants coverage of defaults, round-trip
behaviour, and edge cases. The interesting cases here are the ones that encode
hard-won measurements: the period table must not be modelled as 1/pwm, the
backward penalty must stay PWM-dependent rather than collapsing back into one
scalar, and phase must stay speed-invariant — that last property is the whole
reason phase is the stored unit rather than milliseconds.

One boundary is worth stating because it was crossed once already. These tests
can only check what gets COMMANDED. Whether the bird actually ends up where it
was sent is a physical claim, and asserting it here would need a speed model —
the revolution period is the only one available in process, and it is exactly
the model the bench refuted for stroke-length runs. Physical outcomes live in
BODY_CAM_CALIBRATION.md §6e, measured with `limit:home`.
"""

import pytest

from nigel_api.bodycam import (
    BACKWARD_RATIO,
    GESTURES,
    PERIOD_FORWARD,
    POSES,
    fields_from_odo,
    gesture_duration_ms,
    period_for,
    phase_from_odo,
    phase_to_ms,
    plan_gesture,
    plan_pose,
    return_ratio,
    travel_ms_to,
)


class TestPeriodTable:
    def test_measured_points_returned_exactly(self):
        for pwm, secs in PERIOD_FORWARD.items():
            assert period_for("forward", pwm) == pytest.approx(secs)

    def test_backward_is_forward_times_the_measured_ratio(self):
        for pwm, ratio in BACKWARD_RATIO.items():
            assert period_for("backward", pwm) == pytest.approx(
                PERIOD_FORWARD.get(pwm, period_for("forward", pwm)) * ratio)

    def test_period_falls_as_pwm_rises(self):
        prev = None
        for pwm in (120, 150, 180, 210, 255):
            p = period_for("forward", pwm)
            if prev is not None:
                assert p < prev, f"period should fall with pwm, {pwm} broke it"
            prev = p

    def test_interpolates_between_measured_points(self):
        # 165 sits between 150 (4.544) and 180 (3.660)
        p = period_for("forward", 165)
        assert 3.660 < p < 4.544

    def test_not_a_one_over_pwm_model(self):
        """period × pwm falls 737 → 627 across the range, so a hyperbola is
        wrong. Guard against anyone 'simplifying' the table into one."""
        products = [pwm * period_for("forward", pwm)
                    for pwm in PERIOD_FORWARD]
        assert max(products) - min(products) > 80, (
            "period*pwm should NOT be near-constant; if it is, the table was "
            "replaced with a 1/pwm model"
        )

    def test_backward_slower_than_forward_at_every_pwm(self):
        for pwm in (100, 120, 150, 180, 210, 255):
            assert period_for("backward", pwm) > period_for("forward", pwm)

    def test_backward_penalty_grows_as_pwm_falls(self):
        """The asymmetry is strongly PWM-dependent — 10.9% at 100 against 2.5%
        at 210 — which is the whole reason the 1.014 scalar was wrong. A future
        edit that flattens this back into one number breaks here.
        """
        ratios = [period_for("backward", p) / period_for("forward", p)
                  for p in (100, 120, 150, 180, 210)]
        assert ratios == sorted(ratios, reverse=True)
        assert ratios[0] - ratios[-1] > 0.05

    def test_session_scale_reaches_backward_too(self):
        """`scale` is measured by homing, which only runs forward. Backward is
        derived from forward so that one measurement corrects both; a stored
        backward absolute would drift out from under it.
        """
        for pwm in (100, 150, 255):
            assert (period_for("backward", pwm, scale=1.1)
                    == pytest.approx(period_for("backward", pwm) * 1.1))

    def test_clamps_outside_table(self):
        """Clamps to the table's own endpoints, derived rather than hardcoded —
        this test asserted 120's value and broke when PWM 100 was measured and
        added, which is exactly the rot worth avoiding."""
        lowest = min(PERIOD_FORWARD)
        highest = max(PERIOD_FORWARD)
        assert period_for("forward", 40) == pytest.approx(PERIOD_FORWARD[lowest])
        assert period_for("forward", 999) == pytest.approx(PERIOD_FORWARD[highest])

    def test_rejects_bad_direction_and_pwm(self):
        with pytest.raises(ValueError):
            period_for("sideways", 120)
        with pytest.raises(ValueError):
            period_for("forward", 0)


class TestPhaseConversion:
    def test_half_revolution_is_half_the_period(self):
        assert phase_to_ms(0.5, "forward", 120) == pytest.approx(6146 / 2, abs=1)

    def test_zero_phase_is_zero_ms(self):
        assert phase_to_ms(0.0, "forward", 120) == 0

    def test_phase_is_speed_invariant(self):
        """The point of storing phase: the same phase is the same cam angle at
        any PWM, even though the millisecond count differs."""
        slow = phase_to_ms(0.25, "forward", 120)
        fast = phase_to_ms(0.25, "forward", 255)
        assert slow > fast
        assert slow / period_for("forward", 120) == pytest.approx(
            fast / period_for("forward", 255), rel=1e-3)

    def test_rejects_out_of_range_phase(self):
        for bad in (-0.01, 1.0, 1.5):
            with pytest.raises(ValueError):
                phase_to_ms(bad, "forward", 120)


class TestPoses:
    def test_home_is_the_index_itself(self):
        direction, phase, conf, _ = POSES["home"]
        assert phase == 0.0
        assert conf == "eye"

    def test_wings_are_a_forward_pose(self):
        """Wings are forward-dominant: 44px of wingspan travel forward against
        5px backward. A wing pose keyed to backward would be wrong."""
        assert POSES["wings_up"][0] == "forward"

    def test_head_poses_are_backward(self):
        for name in ("look_right", "turn_away", "head_down"):
            assert POSES[name][0] == "backward", f"{name} should be backward"

    def test_every_pose_declares_confidence(self):
        for name, (_d, _p, conf, desc) in POSES.items():
            assert conf in ("eye", "measured"), f"{name} has bogus confidence"
            assert desc, f"{name} needs a description"

    def test_plan_pose_homes_first(self):
        cmds = plan_pose("wings_up")
        assert cmds[0].startswith("limit:home:")

    def test_plan_pose_uses_the_poses_own_direction(self):
        assert "body:run:backward:" in plan_pose("turn_away")[1]
        assert "body:run:forward:" in plan_pose("wings_up")[1]

    def test_home_pose_needs_no_travel(self):
        assert plan_pose("home") == ["limit:home:120"]

    def test_unknown_pose_raises(self):
        with pytest.raises(KeyError):
            plan_pose("moonwalk")


class TestGestures:
    def test_flourish_brackets_the_measured_peak(self):
        """The lift peaks at phase 0.08. Take 1 put it at 0.05 from two coarse
        samples; the 0.02-resolution sweep corrected it."""
        direction, lo, hi, _ = GESTURES["flourish"]
        assert direction == "forward"
        assert lo < 0.08 < hi

    def test_look_around_is_backward(self):
        assert GESTURES["look_around"][0] == "backward"

    def test_all_gestures_have_a_forward_span(self):
        for name, (_d, lo, hi, _desc) in GESTURES.items():
            assert hi > lo, f"{name} has a non-positive span"
            assert 0.0 <= lo < 1.0 and 0.0 < hi <= 1.0

    def test_repeat_returns_between_passes(self):
        cmds = plan_gesture("flourish", repeat=3)
        runs = [c for c in cmds if c.startswith("body:run:")]
        fwd = [c for c in runs if ":forward:" in c]
        back = [c for c in runs if ":backward:" in c]
        # lead-in + 3 passes forward, 2 returns backward
        assert len(fwd) == 4
        assert len(back) == 2

    def test_single_repeat_has_no_return(self):
        cmds = plan_gesture("flourish", repeat=1)
        assert not any(":backward:" in c for c in cmds)

    def test_return_leg_uses_the_measured_multiplier(self):
        """The return leg is scaled by a MEASURED constant, not the period.

        Physical no-drift cannot be asserted here: computing net travel needs a
        speed model, and the revolution period — the only model available in
        process — is precisely the one the bench refuted for stroke-length
        runs. So this pins the commanded ratio, and BODY_CAM_CALIBRATION §6e
        holds the measured outcome.
        """
        for pwm in (100, 150, 255):
            cmds = plan_gesture("flourish", pwm=pwm, repeat=2)
            runs = [c for c in cmds if c.startswith("body:run:")]
            out = int([c for c in runs if ":forward:" in c][-1].rsplit(":", 1)[1])
            back = int([c for c in runs if ":backward:" in c][0].rsplit(":", 1)[1])
            assert back == pytest.approx(out * return_ratio("flourish", pwm), abs=1)

    def test_unmeasured_gesture_returns_with_equal_legs(self):
        """`bow` has no calibration, so it must not be given a guessed one."""
        cmds = plan_gesture("bow", pwm=150, repeat=2)
        runs = [c for c in cmds if c.startswith("body:run:")]
        out = int([c for c in runs if ":forward:" in c][-1].rsplit(":", 1)[1])
        back = int([c for c in runs if ":backward:" in c][0].rsplit(":", 1)[1])
        assert return_ratio("bow", 150) == 1.0
        assert back == out

    def test_duration_grows_with_repeats(self):
        one = gesture_duration_ms("flourish", repeat=1)
        two = gesture_duration_ms("flourish", repeat=2)
        assert two > one

    def test_faster_pwm_is_a_shorter_gesture(self):
        slow = gesture_duration_ms("bow", pwm=120)
        fast = gesture_duration_ms("bow", pwm=255)
        assert fast < slow

    def test_rejects_bad_repeat(self):
        with pytest.raises(ValueError):
            plan_gesture("flourish", repeat=0)

    def test_unknown_gesture_raises(self):
        with pytest.raises(KeyError):
            plan_gesture("breakdance")


class TestCommandsAreValidFirmwareSyntax:
    """The firmware rejects malformed commands, so plans must match its parser:
    body:run:<forward|backward>:<pwm>:<ms> with 1 <= ms <= 300000."""

    def test_every_run_command_parses(self):
        plans = [plan_pose(n) for n in POSES] + \
                [plan_gesture(n, repeat=2) for n in GESTURES]
        for cmds in plans:
            for c in cmds:
                if not c.startswith("body:run:"):
                    continue
                parts = c.split(":")
                assert len(parts) == 5, f"bad arity: {c}"
                assert parts[2] in ("forward", "backward"), c
                assert 0 < int(parts[3]) <= 255, c
                assert 1 <= int(parts[4]) <= 300000, c


class TestPeriodScale:
    """The table is a cold-bird snapshot from 2026-07-26 and the bird moves on.

    Measured 2026-07-31 on esp-1: forward at PWM 120 ran ~5.96s against the
    table's 6.146 — 3% fast — with ~1.5% of warm-up drift on top. Harmless
    across a gesture's 0.08 rev span, ~0.03 phase across a full-revolution
    commute. `scale` carries today's condition without editing the reference.
    """

    def test_scale_multiplies_the_period(self):
        assert period_for("forward", 120, 2.0) == \
            pytest.approx(2 * period_for("forward", 120))

    def test_default_scale_leaves_the_table_untouched(self):
        assert period_for("forward", 120) == pytest.approx(6.146)
        assert period_for("forward", 120, 1.0) == pytest.approx(6.146)

    def test_scale_applies_once_on_the_derived_backward_period(self):
        """Backward is forward × ratio. The scale must multiply that product
        once; applying it to the forward term as well would square it, turning
        a 3% correction into 6%."""
        for pwm in (120, 255):
            assert period_for("backward", pwm, 2.0) == \
                pytest.approx(2 * period_for("backward", pwm))

    def test_scale_applies_once_on_the_interpolated_backward_branch(self):
        assert period_for("backward", 180, 2.0) == \
            pytest.approx(2 * period_for("backward", 180))

    def test_a_fast_bird_needs_less_time_for_the_same_travel(self):
        """The whole point: if the bird runs 3% fast, the same commanded
        milliseconds cover 3% more cam, so the command must be 3% shorter."""
        table = phase_to_ms(0.5, "forward", 120)
        fast = phase_to_ms(0.5, "forward", 120, 5.96 / 6.146)
        assert fast < table
        assert fast == pytest.approx(table * 5.96 / 6.146, rel=1e-3)

    def test_travel_ms_to_honours_the_scale(self):
        assert travel_ms_to(0.0, 0.5, 120, 0.9) == \
            pytest.approx(travel_ms_to(0.0, 0.5, 120) * 0.9, rel=1e-3)

    def test_phase_from_odo_honours_the_scale(self):
        """Odometry converts elapsed ms into phase, so a bird running fast has
        covered MORE phase than the table would credit it with."""
        odo = "OK: index=2 since_index_ms=0 fwd_ms=3073 bwd_ms=0"
        assert phase_from_odo(odo) == pytest.approx(0.5, abs=1e-3)
        assert phase_from_odo(odo, 5.96 / 6.146) == pytest.approx(0.5157, abs=1e-3)


class TestFieldsFromOdo:
    def test_extracts_key_value_tokens(self):
        got = fields_from_odo("OK: index=4 home_result=found home_ms=5727")
        assert got == {"index": "4", "home_result": "found", "home_ms": "5727"}

    def test_junk_is_empty_not_an_error(self):
        assert fields_from_odo("") == {}
        assert fields_from_odo("ERR: nope") == {}
