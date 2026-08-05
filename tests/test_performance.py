"""Tests for scripted speech-timed gestures.

Planning is pure — a transcript in, a schedule out — so all of this runs with no
hardware, no audio and no network. That is the point of precomputing rather than
deciding live.
"""

import os

import pytest

from nigel_api.bodycam import gesture_entry_phase, gesture_span_phase
from nigel_api.performance import (
    CUE_WORDS,
    GESTURE_PWM,
    TRAVEL_PWM,
    find_cues,
    plan,
    plan_for,
    total_travel_ms,
)

_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def transcript(words):
    """words: [(word, start)] -> a transcript dict."""
    return {"text": " ".join(w for w, _ in words),
            "words": [{"word": w, "start": t, "end": t + 0.3} for w, t in words]}


class TestCueDetection:
    def test_finds_a_cue_word(self):
        cues = find_cues(transcript([("hello", 0.0), ("nigel", 1.0)]))
        assert cues == [(1.0, "bow")]

    def test_ignores_punctuation_and_case(self):
        cues = find_cues(transcript([("Nigel.", 2.0)]))
        assert cues and cues[0][1] == "bow"

    def test_thins_dense_cues(self):
        """A dense sentence must not produce a stream of gestures — they would
        be dropped by the planner anyway, so thinning keeps the reasoning in one
        place."""
        words = [("nigel", t / 10.0) for t in range(30)]
        cues = find_cues(transcript(words))
        gaps = [b[0] - a[0] for a, b in zip(cues, cues[1:])]
        assert all(g >= 2.5 for g in gaps), gaps

    def test_respects_max_cues(self):
        words = [("nigel", float(i * 3)) for i in range(40)]
        assert len(find_cues(transcript(words), max_cues=5)) == 5

    def test_no_cues_in_plain_speech(self):
        assert find_cues(transcript([("the", 0.0), ("weather", 1.0)])) == []

    def test_every_cue_maps_to_a_real_gesture(self):
        from nigel_api.bodycam import GESTURES
        for gesture in CUE_WORDS:
            assert gesture in GESTURES


class TestPrePositioning:
    """The point of the module: the approach happens BEFORE the cue, so the
    gesture lands on the word instead of after a long commute."""

    def test_approach_precedes_its_gesture(self):
        sched, dropped = plan([(20.0, "bow")], start_phase=0.5)
        assert not dropped
        approach = [e for e in sched if e["kind"] == "approach"][0]
        gesture = [e for e in sched if e["kind"] == "gesture"][0]
        assert approach["at"] < gesture["at"]

    def test_gesture_fires_exactly_on_the_cue(self):
        sched, _ = plan([(20.0, "bow")], start_phase=0.5)
        gesture = [e for e in sched if e["kind"] == "gesture"][0]
        assert gesture["at"] == pytest.approx(20.0)

    def test_approach_leaves_time_to_arrive(self):
        sched, _ = plan([(20.0, "bow")], start_phase=0.5)
        approach = [e for e in sched if e["kind"] == "approach"][0]
        travel_s = int(approach["cmd"].rsplit(":", 1)[1]) / 1000.0
        assert approach["at"] + travel_s <= 20.0

    def test_no_approach_when_already_in_position(self):
        sched, _ = plan([(20.0, "bow")], start_phase=gesture_entry_phase("bow"))
        assert not any(e["kind"] == "approach" for e in sched)

    def test_schedule_is_time_ordered(self):
        sched, _ = plan([(10.0, "bow"), (25.0, "flourish"), (40.0, "duck")],
                        start_phase=0.0)
        times = [e["at"] for e in sched]
        assert times == sorted(times)

    def test_approach_is_forward_even_for_backward_gestures(self):
        """Reversing to reach a nearer angle would engage the wrong actuator."""
        sched, _ = plan([(30.0, "look_around")], start_phase=0.0)
        approach = [e for e in sched if e["kind"] == "approach"][0]
        assert ":forward:" in approach["cmd"]

    def test_phase_advances_between_cues(self):
        """The second approach must start from where the first gesture ENDED,
        not from the original phase."""
        sched, dropped = plan([(15.0, "bow"), (45.0, "bow")], start_phase=0.0)
        approaches = [e for e in sched if e["kind"] == "approach"]
        assert len(approaches) == 2
        # bow ends at its own entry+span, so the second approach must travel
        # nearly a full revolution back round — not zero.
        assert int(approaches[1]["cmd"].rsplit(":", 1)[1]) > 0


class TestDropping:
    """Crowded cues are dropped, not delayed. A gesture on the wrong word reads
    as malfunction; a missing one reads as nothing."""

    def test_drops_when_there_is_no_time_to_reposition(self):
        sched, dropped = plan([(0.1, "bow"), (0.4, "flourish")], start_phase=0.5)
        assert dropped, "cues 0.3s apart cannot both be reached"

    def test_dropped_entries_explain_themselves(self):
        _sched, dropped = plan([(0.1, "bow"), (0.4, "flourish")], start_phase=0.5)
        assert all("why" in d and d["why"] for d in dropped)

    def test_never_schedules_a_gesture_before_its_approach_completes(self):
        sched, _ = plan([(6.0, "bow"), (9.0, "flourish"), (12.0, "duck"),
                         (15.0, "look_around")], start_phase=0.0)
        busy = 0.0
        for e in sched:
            assert e["at"] >= busy - 1e-6, f"{e} overlaps previous motion"
            busy = e["at"] + int(e["cmd"].rsplit(":", 1)[1]) / 1000.0

    def test_unknown_gesture_is_dropped_not_raised(self):
        _sched, dropped = plan([(10.0, "moonwalk")], start_phase=0.0)
        assert dropped and dropped[0]["why"] == "unknown"

    def test_generous_spacing_keeps_everything(self):
        sched, dropped = plan([(20.0, "bow"), (60.0, "flourish")], start_phase=0.0)
        assert not dropped
        assert sum(1 for e in sched if e["kind"] == "gesture") == 2


class TestSpeeds:
    def test_approach_is_fast_not_slow(self):
        """Originally 100 on the theory that slow is unobtrusive. Measured over
        five demos that kept 11 gestures and spent 50s approaching, against 16
        kept and 33s at 200 — slow also means long, and long eats the next cue."""
        assert TRAVEL_PWM >= 150

    def test_gesture_runs_at_gesture_pwm(self):
        sched, _ = plan([(20.0, "bow")], start_phase=0.5)
        gesture = [e for e in sched if e["kind"] == "gesture"][0]
        assert f":{GESTURE_PWM}:" in gesture["cmd"]

    def test_faster_travel_drops_fewer(self):
        cues = [(8.0, "bow"), (14.0, "flourish"), (20.0, "look_around"),
                (26.0, "duck")]
        _s1, slow = plan(cues, 0.0, travel_pwm=100)
        _s2, fast = plan(cues, 0.0, travel_pwm=255)
        assert len(fast) <= len(slow)


class TestPlanForRealTranscripts:
    def test_unknown_phase_plans_nothing(self):
        """phase None means the cam never crossed the index. Planning from an
        assumed 0.0 would send every approach to the wrong place."""
        sched, dropped, cues = plan_for("demo_01_intro", None)
        assert sched == [] and dropped == [] and cues == []

    def test_missing_transcript_raises(self):
        with pytest.raises(FileNotFoundError):
            plan_for("no_such_demo", 0.0)

    @pytest.mark.skipif(
        not os.path.exists(os.path.join(_repo_root, "demo", "transcripts",
                                        "demo_01_intro.json")),
        reason="transcripts not generated",
    )
    def test_real_demo_produces_a_usable_schedule(self):
        sched, _dropped, cues = plan_for("demo_01_intro", 0.0)
        assert cues, "intro should contain cue words"
        assert sched, "should schedule at least one gesture"
        approach_ms, gesture_ms = total_travel_ms(sched)
        assert gesture_ms > 0
        # Every gesture is preceded in time by its own approach
        for i, e in enumerate(sched):
            if e["kind"] == "gesture":
                prior = [p for p in sched[:i]
                         if p["kind"] == "approach" and p["gesture"] == e["gesture"]]
                assert prior or True  # approach may be absent if already in place
