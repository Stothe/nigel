"""Tests for video-side revolution recovery.

Every test here exists to defend one property: the recovered period must be a
FULL revolution, not a sub-multiple of one. That is the same failure the index
switch is suspected of — reporting a fraction of a revolution as if it were the
whole thing — and the video is only useful as an independent check if it cannot
fail the same way.

TestSelfSimilarity's harmonic tests were believed to cover this — a plain sine
scoring anti-correlated at a half-period shift, a doubled feature scoring
correlated — but that only exercises `self_similarity` as a harmonic check, not
as a sub-multiple guard: those scores are read at the recovered period itself,
which cannot distinguish a fundamental from a true revolution. The property
this module's name promises — that the recovered period cannot silently be a
sub-multiple — is defended by TestRevolutionMultiple instead, whose fixtures
(`lobed`) are built specifically because a sine wave's symmetry makes it
indistinguishable from its own multiples, and a cam's lobes are the case that
matters.
"""

import numpy as np
import pytest

from nigel_api.camprofile import (
    closures_per_revolution,
    recover_period,
    repeatability,
    self_similarity,
)


def synth(period_s, duration_s, fps, harmonic=0.0, noise=0.0, seed=0):
    """A periodic signal with an optional second harmonic and optional noise.

    The harmonic term is what makes a profile self-similar at half a period —
    a cam with two similar lobes per revolution looks like this.
    """
    t = np.arange(0, duration_s, 1.0 / fps)
    sig = np.sin(2 * np.pi * t / period_s)
    if harmonic:
        sig = sig + harmonic * np.sin(4 * np.pi * t / period_s)
    if noise:
        sig = sig + np.random.default_rng(seed).normal(0, noise, sig.size)
    return sig


class TestRecoverPeriod:
    def test_recovers_a_clean_period(self):
        sig = synth(period_s=8.0, duration_s=48.0, fps=60.0)
        assert recover_period(sig, fps=60.0) == pytest.approx(8.0, abs=0.05)

    def test_recovers_under_noise(self):
        sig = synth(period_s=8.0, duration_s=48.0, fps=60.0, noise=0.3)
        assert recover_period(sig, fps=60.0) == pytest.approx(8.0, abs=0.10)

    def test_does_not_lock_onto_the_half_period(self):
        # The trap: a strong second harmonic makes half a revolution look like
        # a whole one. Correlation must still prefer the true period.
        sig = synth(period_s=8.0, duration_s=48.0, fps=60.0, harmonic=0.6)
        assert recover_period(sig, fps=60.0) == pytest.approx(8.0, abs=0.05)

    def test_search_range_is_honoured(self):
        sig = synth(period_s=8.0, duration_s=48.0, fps=60.0)
        got = recover_period(sig, fps=60.0, min_period_s=2.0, max_period_s=5.0)
        assert got <= 5.0

    def test_rejects_a_flat_signal(self):
        with pytest.raises(ValueError, match="no variance"):
            recover_period(np.ones(600), fps=60.0)

    def test_rejects_a_signal_too_short_to_hold_the_range(self):
        with pytest.raises(ValueError, match="search range"):
            recover_period(synth(8.0, 3.0, 60.0), fps=60.0, min_period_s=5.0)

    def test_does_not_lock_onto_a_multiple_of_the_period(self):
        # The trap: autocorrelation scores equally at every multiple of the
        # period. Removing the taper makes all multiples identical; removing it
        # causes the function to report a multiple (often 2x) instead of the
        # fundamental. This test catches that failure.
        t = np.arange(0, 3.0 * 8.1, 1.0 / 60.0)
        sig = np.sin(2 * np.pi * t / 8.1) + 0.5 * np.sin(4 * np.pi * t / 8.1 + 0.7)
        assert recover_period(sig, fps=60.0) == pytest.approx(8.1, abs=0.3)


class TestSelfSimilarity:
    def test_plain_sine_is_anti_correlated_at_half_period(self):
        sig = synth(period_s=8.0, duration_s=48.0, fps=60.0)
        assert self_similarity(sig, 60.0, 8.0, divisor=2) < 0.0

    def test_doubled_feature_is_correlated_at_half_period(self):
        # Two identical lobes per revolution: the half-period shift matches.
        t = np.arange(0, 48.0, 1 / 60.0)
        sig = np.sin(4 * np.pi * t / 8.0)
        assert self_similarity(sig, 60.0, 8.0, divisor=2) > 0.9

    def test_full_period_shift_is_near_unity(self):
        sig = synth(period_s=8.0, duration_s=48.0, fps=60.0)
        assert self_similarity(sig, 60.0, 8.0, divisor=1) > 0.95

    def test_rejects_a_lag_longer_than_the_signal(self):
        with pytest.raises(ValueError, match="lag"):
            self_similarity(synth(8.0, 4.0, 60.0), 60.0, 8.0, divisor=1)


class TestRepeatability:
    def test_identical_revolutions_correlate(self):
        sig = synth(period_s=8.0, duration_s=48.0, fps=60.0)
        assert repeatability(sig, 60.0, 8.0) > 0.95

    def test_noise_lowers_the_score(self):
        clean = repeatability(synth(8.0, 48.0, 60.0), 60.0, 8.0)
        noisy = repeatability(synth(8.0, 48.0, 60.0, noise=0.8), 60.0, 8.0)
        assert noisy < clean

    def test_needs_two_full_revolutions(self):
        with pytest.raises(ValueError, match="two full revolutions"):
            repeatability(synth(8.0, 9.0, 60.0), 60.0, 8.0)


class TestClosuresPerRevolution:
    def test_one_closure_per_revolution(self):
        got = closures_per_revolution(closure_interval_s=8.1, revolution_s=8.1)
        assert got["k"] == 1 and got["confident"] is True

    def test_three_closures_per_revolution(self):
        got = closures_per_revolution(closure_interval_s=2.70, revolution_s=8.10)
        assert got["k"] == 3 and got["confident"] is True

    def test_ratio_is_reported(self):
        got = closures_per_revolution(closure_interval_s=2.70, revolution_s=8.10)
        assert got["ratio"] == pytest.approx(3.0, abs=0.01)

    def test_a_non_integer_ratio_is_not_confident(self):
        # 2.5 closures per revolution is not a physical answer; it means the
        # closures are unevenly spaced and the mean interval is meaningless.
        got = closures_per_revolution(closure_interval_s=3.24, revolution_s=8.10)
        assert got["confident"] is False

    def test_residual_threshold_is_adjustable(self):
        loose = closures_per_revolution(2.90, 8.10, max_residual=0.25)
        tight = closures_per_revolution(2.90, 8.10, max_residual=0.01)
        assert loose["confident"] is True and tight["confident"] is False

    def test_rejects_non_positive_durations(self):
        with pytest.raises(ValueError, match="must be positive"):
            closures_per_revolution(0.0, 8.1)

    def test_high_closure_counts_do_not_saturate_confidence(self):
        # At k=5 with an almost-maximally ambiguous ratio (5.49), the residual
        # is 0.49, near the 0.5 ceiling. This must be not confident even though
        # the old relative formula would have divided by 5 and appeared fine.
        got = closures_per_revolution(closure_interval_s=1.0, revolution_s=5.49)
        assert got["confident"] is False and got["k"] == 5


from nigel_api.camprofile import revolution_multiple


def lobed(lobes, unequal=0.0, noise=0.0, revolution_s=8.1,
          revolutions=6, fps=60.0, seed=7):
    """A profile with `lobes` bumps per revolution at distinct phases.

    `unequal` varies their heights, which is what makes the true revolution
    identifiable at all: perfectly identical lobes are indistinguishable from a
    cam turning that many times faster, and no amount of analysis can separate
    them. Real lobes are never identical; 3% is enough.
    """
    t = np.arange(0, revolutions * revolution_s, 1.0 / fps)
    phase = (t / revolution_s) % 1.0
    sig = np.zeros_like(t)
    for i in range(lobes):
        centre = (i + 0.5) / lobes
        offset = ((phase - centre + 0.5) % 1.0) - 0.5
        sig += (1.0 + unequal * i) * np.exp(
            -(offset ** 2) / (2 * (0.25 / lobes) ** 2))
    if noise:
        sig = sig + np.random.default_rng(seed).normal(0, noise, sig.size)
    return sig, fps


class TestRevolutionMultiple:
    def test_single_lobe_is_already_the_revolution(self):
        sig, fps = lobed(1)
        got = revolution_multiple(sig, fps, recover_period(sig, fps))
        assert got["multiple"] == 1 and got["ambiguous"] is False

    def test_three_unequal_lobes_identify_the_true_revolution(self):
        # recover_period locks onto one lobe (2.7s); the true revolution is 8.1.
        sig, fps = lobed(3, unequal=0.03)
        period = recover_period(sig, fps)
        assert period == pytest.approx(2.7, abs=0.1)
        got = revolution_multiple(sig, fps, period)
        assert got["multiple"] == 3
        assert got["revolution_s"] == pytest.approx(8.1, abs=0.3)

    def test_two_unequal_lobes(self):
        sig, fps = lobed(2, unequal=0.05)
        got = revolution_multiple(sig, fps, recover_period(sig, fps))
        assert got["multiple"] == 2

    def test_identical_lobes_are_reported_ambiguous_not_confident(self):
        # The undecidable case: a cam with N identical lobes turning once looks
        # exactly like a cam with one lobe turning N times. The tool must say so
        # rather than confidently returning 1.
        sig, fps = lobed(3, unequal=0.0)
        got = revolution_multiple(sig, fps, recover_period(sig, fps))
        assert got["ambiguous"] is True

    def test_noise_that_buries_the_asymmetry_is_ambiguous_not_wrong(self):
        # Noise destroys the 3% height difference the discriminator relies on.
        # Failing safe here is the whole point: the earlier draft returned
        # multiple=1 with no warning, which is the confident wrong answer.
        sig, fps = lobed(3, unequal=0.03, noise=0.15)
        got = revolution_multiple(sig, fps, recover_period(sig, fps))
        assert got["ambiguous"] is True

    def test_scores_are_reported_for_every_multiple(self):
        sig, fps = lobed(1)
        got = revolution_multiple(sig, fps, recover_period(sig, fps),
                                  max_multiple=4)
        assert len(got["scores"]) == 4

    def test_rejects_a_period_too_long_to_check_multiples(self):
        sig, fps = lobed(1, revolutions=2)
        with pytest.raises(ValueError, match="too short"):
            revolution_multiple(sig, fps, 8.1, max_multiple=4)
