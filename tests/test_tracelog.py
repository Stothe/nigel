"""Tests for the firmware edge-trace parser.

The trace is the only microsecond-resolution view of the index switch, and the
whole Part 0 question turns on reading it correctly. Two properties matter more
than the rest: overflow must never pass silently (the ring is 64 edges and drops
the OLDEST, so an overflowed trace is missing exactly the part that anchors it),
and contact chatter must be distinguishable from genuine separate closures —
that distinction decides whether this is a firmware debounce fix or a mechanical
design problem.
"""

import pytest

from nigel_api.tracelog import (
    CLOSED,
    classify_intervals,
    closures,
    edges_per_closure,
    intervals_s,
    parse_trace,
)


class TestParseTrace:
    def test_cumulative_offsets_from_deltas(self):
        got = parse_trace("OK: trace n=4 of 4 +0:0 +3000:1 +2700000:0 +3000:1")
        assert got["edges"] == [(0, 0), (3000, 1), (2703000, 0), (2706000, 1)]

    def test_reports_kept_and_total(self):
        got = parse_trace("OK: trace n=2 of 2 +0:0 +5000:1")
        assert (got["kept"], got["total"]) == (2, 2)

    def test_overflow_detected_when_total_exceeds_kept(self):
        reply = "OK: trace n=2 of 91 +0:0 +5000:1"
        assert parse_trace(reply)["overflowed"] is True

    def test_no_overflow_when_ring_not_wrapped(self):
        assert parse_trace("OK: trace n=2 of 2 +0:0 +5000:1")["overflowed"] is False

    def test_empty_trace_has_no_edges(self):
        got = parse_trace("OK: trace n=0 of 0")
        assert got["edges"] == [] and got["overflowed"] is False

    def test_rejects_non_trace_reply(self):
        with pytest.raises(ValueError, match="not a limit:trace reply"):
            parse_trace("OK: run forward pwm=100 for 24000ms")

    def test_rejects_header_count_mismatch(self):
        with pytest.raises(ValueError, match="header says 5"):
            parse_trace("OK: trace n=5 of 5 +0:0 +3000:1")


class TestClosures:
    def test_closure_is_a_falling_edge(self):
        edges = [(0, CLOSED), (3000, 1), (2703000, CLOSED), (2706000, 1)]
        assert closures(edges) == [0, 2703000]

    def test_chatter_within_window_coalesces_to_one_closure(self):
        # Four falling edges inside 1ms is one bouncing contact, not four passes.
        edges = [(0, CLOSED), (200, 1), (400, CLOSED), (600, 1),
                 (800, CLOSED), (1000, 1)]
        assert closures(edges, coalesce_us=5000) == [0]

    def test_closures_beyond_window_stay_separate(self):
        edges = [(0, CLOSED), (1000, 1), (6000, CLOSED), (7000, 1)]
        assert closures(edges, coalesce_us=5000) == [0, 6000]

    def test_edges_per_closure_flags_chatter(self):
        # Separate contacts must be a REVOLUTION apart, not milliseconds. The
        # earlier version of this fixture put them 6ms apart, which the fastest
        # revolution (2.460s at PWM 255) makes impossible, and which the 5ms
        # window scored as two contacts.
        clean = [(0, CLOSED), (1000, 1), (2703000, CLOSED), (2704000, 1)]
        chattery = [(0, CLOSED), (200, 1), (400, CLOSED), (600, 1),
                    (800, CLOSED), (1000, 1)]
        assert edges_per_closure(clean) == 2.0
        assert edges_per_closure(chattery) == 6.0


class TestDwellIsOneContact:
    """The break edge is the same contact ending, not the next one starting.

    Fixtures are the measured 2026-08-01 shape: a make edge with bounce, a
    72-109ms dwell, a break edge with bounce, then a multi-second gap. See
    BODY_CAM_CALIBRATION.md §6d.
    """

    # One revolution, forward: make at 0 (3 bounces inside 358us), 82.6ms
    # dwell, break bounce, then 7.84s open.
    ONE_REV = [(0, CLOSED), (123, 1), (136, CLOSED), (201, 1), (358, CLOSED),
               (82933, CLOSED), (82972, 1)]

    def two_revolutions(self):
        return self.ONE_REV + [(us + 7927263, lvl) for us, lvl in self.ONE_REV]

    def test_a_dwell_is_one_closure_not_two(self):
        assert closures(self.ONE_REV) == [0]

    def test_two_revolutions_give_two_closures(self):
        assert closures(self.two_revolutions()) == [0, 7927263]

    def test_the_old_5ms_window_split_every_revolution(self):
        """The regression, stated as the defect it was.

        5ms sits below the dwell, so the make and the break of a single contact
        landed in different groups and one revolution scored as two closures.
        """
        assert len(closures(self.ONE_REV, coalesce_us=5000)) == 2

    def test_intervals_are_revolutions_not_dwells(self):
        """The consequence downstream: a uniform trace read as irregular.

        Splitting each contact interleaves ~0.08s dwells with ~7.9s revolutions,
        so classify_intervals sees alternating short and long gaps.
        """
        good = intervals_s(closures(self.two_revolutions()))
        bad = intervals_s(closures(self.two_revolutions(), coalesce_us=5000))
        assert good == pytest.approx([7.927263])
        assert classify_intervals(good) != "irregular"
        assert len(bad) == 3 and min(bad) < 0.1

    def test_window_still_separates_the_fastest_revolution(self):
        """500ms must not merge real revolutions at the top speed, 2.460s."""
        fast = self.ONE_REV + [(us + 2460000, lvl) for us, lvl in self.ONE_REV]
        assert closures(fast) == [0, 2460000]

    def test_edges_per_closure_is_zero_without_closures(self):
        assert edges_per_closure([(0, 1), (500, 1)]) == 0.0


class TestIntervals:
    def test_intervals_are_seconds(self):
        assert intervals_s([0, 2703000, 5406000]) == pytest.approx([2.703, 2.703])

    def test_single_closure_yields_no_interval(self):
        assert intervals_s([0]) == []

    def test_uniform_intervals(self):
        assert classify_intervals([2.70, 2.71, 2.69, 2.70]) == "uniform"

    def test_alternating_intervals_are_patterned(self):
        assert classify_intervals([2.0, 4.0, 2.0, 4.0, 2.0, 4.0]) == "patterned-2"

    def test_three_lobe_pattern(self):
        got = classify_intervals([1.0, 2.0, 5.0, 1.0, 2.0, 5.0])
        assert got == "patterned-3"

    def test_random_intervals_are_irregular(self):
        assert classify_intervals([1.0, 4.7, 2.2, 9.1, 0.4, 6.3]) == "irregular"

    def test_too_few_intervals_is_insufficient(self):
        assert classify_intervals([2.7]) == "insufficient"

    def test_tolerance_is_adjustable(self):
        # 10% spread: uniform at a loose tolerance, not at a tight one.
        assert classify_intervals([2.0, 2.2], tolerance=0.15) == "uniform"
        assert classify_intervals([2.0, 2.2], tolerance=0.01) != "uniform"
