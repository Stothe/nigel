"""Tests for the pure analysis layer of the body repeatability harness.

Everything here runs without a bird. The functions under test are the ones that
turn firmware replies into numbers, which is where a harness goes silently wrong
— a bounce burst mistaken for two revolutions, or a phase straddling the wrap
point inflating a standard deviation, both produce plausible output.
"""
import pytest

from nigel_api import bodycheck


# ── parse_trace ────────────────────────────────────────────────────────────

def test_parse_trace_accumulates_deltas_into_absolute_times():
    reply = "OK: trace n=3 of 3 +0:0 +1000:1 +2500:0"
    assert bodycheck.parse_trace(reply) == [(0, 0), (1000, 1), (3500, 0)]


def test_parse_trace_empty_when_no_edges():
    assert bodycheck.parse_trace("OK: trace n=0 of 0") == []


def test_parse_trace_ignores_the_header_tokens():
    # "n=3" and "of" must not be mistaken for edge tokens.
    reply = "OK: trace n=1 of 97 +0:1"
    assert bodycheck.parse_trace(reply) == [(0, 1)]


# ── group_contacts ─────────────────────────────────────────────────────────

def test_group_contacts_collapses_a_bounce_burst_into_one_contact():
    """Five edges inside 5ms are one cam pass, not five revolutions.

    This is the failure that would quietly halve every measured period.
    """
    edges = [(0, 0), (1_000, 1), (2_000, 0), (3_000, 1), (4_000, 0)]
    assert bodycheck.group_contacts(edges, bounce_us=200_000) == [0]


def test_group_contacts_separates_edges_beyond_the_bounce_window():
    edges = [(0, 0), (1_000, 1), (6_146_000, 0), (6_147_000, 1)]
    assert bodycheck.group_contacts(edges, bounce_us=200_000) == [0, 6_146_000]


def test_group_contacts_times_a_contact_from_its_first_low_edge():
    """The contact instant is the falling edge, not whatever started the group."""
    edges = [(0, 1), (500, 0), (1_000, 1)]
    assert bodycheck.group_contacts(edges, bounce_us=200_000) == [500]


def test_group_contacts_drops_groups_with_no_closure():
    """A group of purely-high edges is EMI, not a cam pass.

    Motor brush noise sprays edges onto the switch lines; a group that never
    goes LOW never saw the contact close.
    """
    edges = [(0, 1), (1_000, 1), (500_000, 0), (501_000, 1)]
    assert bodycheck.group_contacts(edges, bounce_us=200_000) == [500_000]


def test_group_contacts_holds_a_full_closure_together():
    """The index closure occupies ~1.6% of a revolution — entry and exit bounce
    are one contact, not two. At PWM 255 that is ~39ms; at PWM 100, ~130ms.
    The default bounce window must span the widest closure and still sit well
    inside the shortest revolution (2.46s)."""
    edges = [(0, 0), (130_000, 1)]
    assert bodycheck.group_contacts(edges, bounce_us=200_000) == [0]


# ── revolution_intervals ───────────────────────────────────────────────────

def test_revolution_intervals_returns_seconds_between_contacts():
    got = bodycheck.revolution_intervals([0, 6_146_000, 12_292_000])
    assert got == pytest.approx([6.146, 6.146])


def test_revolution_intervals_needs_two_contacts():
    assert bodycheck.revolution_intervals([500]) == []
    assert bodycheck.revolution_intervals([]) == []


# ── phase_from_home_ms ─────────────────────────────────────────────────────

def test_phase_from_home_ms_recovers_the_parked_phase():
    """A home from phase q travels (1-q) of a revolution."""
    assert bodycheck.phase_from_home_ms(3073, 6.146) == pytest.approx(0.5)


def test_phase_from_home_ms_does_not_wrap_a_spinup_overshoot():
    """Homing a full revolution overshoots by spin-up (~40ms), giving a slightly
    negative phase. Wrapping that to 0.993 would put repeats of the same park on
    opposite sides of the circle and inflate their sd by two orders of
    magnitude. It stays negative; circular_error handles comparison."""
    got = bodycheck.phase_from_home_ms(6186, 6.146)
    assert got < 0
    assert got == pytest.approx(-0.0065, abs=1e-4)


# ── circular_error ─────────────────────────────────────────────────────────

def test_circular_error_is_signed_and_takes_the_short_way():
    assert bodycheck.circular_error(0.52, 0.50) == pytest.approx(0.02)
    assert bodycheck.circular_error(0.48, 0.50) == pytest.approx(-0.02)


def test_circular_error_crosses_the_wrap_point():
    assert bodycheck.circular_error(0.99, 0.01) == pytest.approx(-0.02)
    assert bodycheck.circular_error(0.01, 0.99) == pytest.approx(0.02)


def test_circular_error_handles_an_unwrapped_negative_phase():
    assert bodycheck.circular_error(-0.007, 0.0) == pytest.approx(-0.007)


# ── summarize ──────────────────────────────────────────────────────────────

def test_summarize_reports_mean_sd_spread_and_n():
    got = bodycheck.summarize([1.0, 2.0, 3.0])
    assert got["n"] == 3
    assert got["mean"] == pytest.approx(2.0)
    assert got["spread"] == pytest.approx(2.0)
    assert got["sd"] == pytest.approx(1.0)


def test_summarize_of_a_single_sample_has_no_sd():
    got = bodycheck.summarize([4.2])
    assert got["n"] == 1
    assert got["mean"] == pytest.approx(4.2)
    assert got["spread"] == pytest.approx(0.0)
    assert got["sd"] is None


def test_summarize_of_nothing_is_empty_not_an_error():
    got = bodycheck.summarize([])
    assert got["n"] == 0
    assert got["mean"] is None
    assert got["sd"] is None


# ── summarize_phases ───────────────────────────────────────────────────────

def test_summarize_phases_measures_spread_across_the_wrap_point():
    """Four parks either side of phase 0. Linear stats would report an sd near
    0.5; the truth is a tight cluster."""
    got = bodycheck.summarize_phases([0.99, 0.995, 0.005, 0.01], target=0.0)
    assert got["sd"] < 0.02
    assert got["spread"] == pytest.approx(0.02, abs=1e-6)
    assert got["mean_error"] == pytest.approx(0.0, abs=1e-6)


def test_summarize_phases_reports_bias_against_the_target():
    got = bodycheck.summarize_phases([0.51, 0.51, 0.51], target=0.50)
    assert got["mean_error"] == pytest.approx(0.01)
    assert got["sd"] == pytest.approx(0.0)


# ── trend ──────────────────────────────────────────────────────────────────

def test_trend_reports_net_drift_across_the_sequence():
    """A warming motor's period falls while it runs. The mean hides that; the
    ordered sequence is the only thing that shows it."""
    got = bodycheck.trend([6.1995, 6.1682, 6.1418, 6.109])
    assert got == pytest.approx(-0.0905, abs=1e-4)


def test_trend_of_a_steady_sequence_is_about_zero():
    assert bodycheck.trend([6.14, 6.15, 6.14, 6.15]) == pytest.approx(0.01)


def test_trend_needs_two_samples():
    assert bodycheck.trend([6.14]) is None
    assert bodycheck.trend([]) is None


# ── flag_high_variance ─────────────────────────────────────────────────────

def test_flag_high_variance_catches_a_missed_closure():
    """§1's backward points at PWM 120 and 255 had sd an order of magnitude
    worse than their neighbours — a missed or doubled closure, not noise. The
    harness must surface that rather than average it in."""
    assert bodycheck.flag_high_variance([6.14, 6.15, 6.13], sd_limit=0.05) is None
    flag = bodycheck.flag_high_variance([6.14, 3.07, 6.15], sd_limit=0.05)
    assert flag is not None
    assert "sd" in flag.lower()


def test_flag_high_variance_needs_enough_samples_to_judge():
    assert bodycheck.flag_high_variance([6.14], sd_limit=0.05) is not None


# ── verdicts ───────────────────────────────────────────────────────────────

def test_check_band_passes_within_the_band():
    got = bodycheck.check_band("park sd", 0.002, limit=0.004)
    assert got["pass"] is True
    assert got["value"] == pytest.approx(0.002)
    assert got["limit"] == pytest.approx(0.004)


def test_check_band_fails_outside_the_band():
    assert bodycheck.check_band("park sd", 0.009, limit=0.004)["pass"] is False


def test_check_band_on_a_missing_measurement_is_not_a_pass():
    """An absent number must never read as a pass — that is how a harness
    reports health it never measured."""
    got = bodycheck.check_band("park sd", None, limit=0.004)
    assert got["pass"] is False


def test_check_relative_band_compares_against_a_baseline():
    assert bodycheck.check_relative("period fwd 120", 6.15, 6.146, tol=0.01)["pass"] is True
    assert bodycheck.check_relative("period fwd 120", 6.80, 6.146, tol=0.01)["pass"] is False


# ── predicted_landing ──────────────────────────────────────────────────────

def test_predicted_landing_of_a_forward_gesture_is_its_hi():
    # flourish runs forward 0.04 -> 0.12.
    assert bodycheck.predicted_landing("flourish") == pytest.approx(0.12)


def test_predicted_landing_of_a_backward_gesture_retreats_from_its_entry():
    """look_around is backward 0.20 -> 0.525, so it enters at forward 0.80 and
    retreats by 0.325, landing at 0.475. Advancing instead would predict 1.125
    -> 0.125, and every run would report an error of twice the span while the
    bird was behaving correctly."""
    assert bodycheck.predicted_landing("look_around") == pytest.approx(0.475)


def test_predicted_landing_wraps_into_phase_range():
    for name in ("flourish", "bow", "look_around", "duck"):
        assert 0.0 <= bodycheck.predicted_landing(name) < 1.0


# ── parse_odo ──────────────────────────────────────────────────────────────

def test_parse_odo_extracts_the_fields_the_harness_needs():
    reply = ("OK: index=4 since_index_ms=120 fwd_ms=9000 bwd_ms=0 "
             "home_result=found home_ms=5727 timed_run=no")
    got = bodycheck.parse_odo(reply)
    assert got["index"] == "4"
    assert got["home_result"] == "found"
    assert got["home_ms"] == "5727"


def test_parse_odo_of_junk_is_empty_not_an_error():
    assert bodycheck.parse_odo("") == {}
