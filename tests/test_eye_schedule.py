"""Tests for in-speech blink gap selection.

Pure functions over beak-open states — no hardware, no clock, no asyncio.
`states` is the per-window boolean list that audio.smooth_open_states()
produces: True = beak open (talking), False = closed (silence).
"""
import random

from nigel_api.eye_schedule import plan_blink_schedule

W = 50  # window_ms, matching audio.WINDOW_MS


def states_from_spec(spec):
    """Build a states list from (is_open, count) pairs, for readability."""
    out = []
    for is_open, n in spec:
        out.extend([is_open] * n)
    return out


class AlwaysTake(random.Random):
    """rng stub whose chance roll always passes."""
    def random(self):
        return 0.0


class NeverTake(random.Random):
    def random(self):
        return 0.999


class TestGapSelection:
    def test_picks_the_midpoint_of_a_qualifying_gap(self):
        # 1s talking, 1s silence, 1s talking -> one 1000ms interior gap.
        states = states_from_spec([(True, 20), (False, 20), (True, 20)])
        got = plan_blink_schedule(states, W, rng=AlwaysTake())
        assert got == [1.5]   # gap spans 1.0-2.0s, midpoint 1.5s

    def test_rejects_gaps_shorter_than_the_minimum(self):
        # 400ms gap, below the 600ms floor.
        states = states_from_spec([(True, 20), (False, 8), (True, 20)])
        assert plan_blink_schedule(states, W, rng=AlwaysTake()) == []

    def test_enforces_spacing_between_accepted_blinks(self):
        # Three 800ms gaps separated by only 200ms of speech. With a 1500ms
        # spacing rule, the 2nd is too close to the 1st and is skipped; by the
        # 3rd, enough time has passed.
        states = states_from_spec([
            (True, 20),
            (False, 16), (True, 4),
            (False, 16), (True, 4),
            (False, 16),
            (True, 20),
        ])
        got = plan_blink_schedule(states, W, rng=AlwaysTake())
        assert len(got) == 2
        assert (got[1] - got[0]) * 1000 >= 1500

    def test_chance_roll_can_reject_every_gap(self):
        states = states_from_spec([(True, 20), (False, 20), (True, 20)])
        assert plan_blink_schedule(states, W, rng=NeverTake()) == []

    def test_a_rejected_gap_does_not_consume_the_spacing_budget(self):
        """Spacing is measured from the last ACCEPTED blink.

        Otherwise a chance-rejected gap would suppress the next one too, and
        the effective rate would fall well below the configured chance.
        """
        states = states_from_spec([
            (True, 20),
            (False, 16), (True, 4),
            (False, 16),
            (True, 20),
        ])
        # A gap-2-only rng: reject the first, accept the second.
        rolls = iter([0.999, 0.0])

        class Scripted(random.Random):
            def random(self):
                return next(rolls)

        got = plan_blink_schedule(states, W, rng=Scripted())
        assert len(got) == 1

    def test_ignores_leading_and_trailing_silence(self):
        """Only interior gaps count — lead-in and tail are not pauses in
        speech, and a blink there has nothing to punctuate."""
        states = states_from_spec([(False, 40), (True, 20), (False, 40)])
        assert plan_blink_schedule(states, W, rng=AlwaysTake()) == []

    def test_empty_and_all_silent_inputs_are_safe(self):
        assert plan_blink_schedule([], W, rng=AlwaysTake()) == []
        assert plan_blink_schedule([False] * 40, W, rng=AlwaysTake()) == []

    def test_all_talking_yields_nothing(self):
        assert plan_blink_schedule([True] * 100, W, rng=AlwaysTake()) == []

    def test_offsets_are_ascending(self):
        states = states_from_spec([
            (True, 20), (False, 20), (True, 40), (False, 20),
            (True, 40), (False, 20), (True, 20),
        ])
        got = plan_blink_schedule(states, W, rng=AlwaysTake())
        assert got == sorted(got)
        assert len(got) >= 2


class TestAgainstRealDemoAudio:
    """The synthetic tests prove the rules; this proves they produce a
    sensible rate on real speech. Skips if the demo WAVs are absent."""

    def test_demo_full_gets_a_natural_blink_rate(self):
        import os
        import pytest

        from nigel_api.audio import compute_envelope, smooth_open_states, WINDOW_MS

        def compute_envelope_binary(wav_path, window_ms=WINDOW_MS, pct=75):
            """Binary open/close envelope, dropping compute_envelope()'s RMS
            values. No production caller needs this two-value form any more
            (see audit task 8b) — kept here as a local helper since this is
            the only place still using it."""
            envelope, duration, _rms = compute_envelope(wav_path, window_ms, pct)
            return envelope, duration

        wav = "demo/demo_full.wav"
        if not os.path.exists(wav):
            pytest.skip("demo audio not present")

        envelope, duration = compute_envelope_binary(wav)
        states = smooth_open_states([s for _, s in envelope], WINDOW_MS)
        offsets = plan_blink_schedule(states, WINDOW_MS, rng=AlwaysTake())

        # ~133s of speech. Verified during planning against this exact
        # algorithm: 49 offsets, one blink every 2.72s — the natural human
        # rate. Bounds are deliberately loose: this guards against "no blinks
        # at all" and "a blink every half second", not against a small change
        # in the smoothing constants.
        rate = duration / max(len(offsets), 1)
        assert len(offsets) >= 20, f"only {len(offsets)} blinks in {duration:.0f}s"
        assert 2.0 <= rate <= 6.0, f"one blink every {rate:.1f}s is not natural"
        # Spacing rule must hold on real audio too.
        for a, b in zip(offsets, offsets[1:]):
            assert (b - a) * 1000 >= 1500
