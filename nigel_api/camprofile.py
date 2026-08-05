"""Recover the cam's revolution period from a video signal, and prove it.

This module exists because the index switch may not be an index. The whole
Part 0 method rests on having ONE observation that does not come from the
switch, and the video is it — the bird visibly returns to the same pose once
per revolution whatever the switch believes.

That only helps if the video cannot fail the same way the switch is suspected
of failing. A cam with two similar lobes per revolution produces a profile that
repeats twice per revolution, and a naive period-finder will lock onto half a
revolution and report it with total confidence — structurally identical to a
multi-closure switch calling a fraction of a revolution "phase zero".

`self_similarity` was believed to be the check that stops that: run at
divisor 2 and 3 against the recovered period, a high score would mean the
period is a sub-multiple. It is not capable of that. It is evaluated AT the
period `recover_period` just returned, so it asks whether the fundamental
repeats at half of itself — and the answer is always no, whether or not that
fundamental is the true revolution. Measured across every multi-lobe profile
built for this module: −0.96 to −1.00, unconditionally. It remains a valid
harmonic check (a profile that is self-similar at a sub-multiple of the
period IS telling you something), but it is not a sub-multiple guard, and
nothing in this module used to close that gap. `revolution_multiple` is the
check that does: it compares the profile against itself at 1×, 2×, 3×, 4×
the recovered period and asks which lag it actually agrees with best, which
`self_similarity`'s single-period evaluation can never do.
"""

from typing import Sequence

import numpy as np


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return 0.0 if denom == 0 else float((a * b).sum() / denom)


def recover_period(signal: Sequence[float], fps: float,
                   min_period_s: float = 2.0,
                   max_period_s: float = 20.0) -> float:
    """Seconds per revolution, from the signal's own periodicity.

    The autocorrelation of a periodic signal scores equally at every integer
    multiple of the period. The raw `np.correlate` output has a triangular
    taper—it decreases for longer lags because fewer samples overlap—which is
    load-bearing: the taper is what breaks the tie and makes the fundamental
    win over its multiples. Removing or inverting it causes the function to
    report a multiple of a revolution instead of the revolution itself, the
    mirror image of the multi-closure switch bug this module was written to
    detect.
    """
    x = np.asarray(signal, dtype=float)
    if x.size < 4:
        raise ValueError("signal too short to hold a period")
    x = x - x.mean()

    ac = np.correlate(x, x, mode="full")[x.size - 1:]
    if ac[0] == 0:
        raise ValueError("signal has no variance")
    ac = ac / ac[0]

    lo = max(1, int(round(min_period_s * fps)))
    hi = min(x.size - 1, int(round(max_period_s * fps)))
    if hi <= lo:
        raise ValueError(
            f"period search range is empty: lag {lo}..{hi} for {x.size} samples")
    return (lo + int(np.argmax(ac[lo:hi + 1]))) / fps


def self_similarity(signal: Sequence[float], fps: float, period_s: float,
                    divisor: int) -> float:
    """Correlation of the profile with itself shifted by `period_s / divisor`.

    Run with divisor 2 and 3 as a gate on `recover_period`. A high score means
    the profile genuinely repeats at a sub-multiple, so the recovered period may
    be a fraction of a revolution and NOTHING derived from it can be trusted.

    A plain single-lobe profile scores strongly NEGATIVE at divisor 2 — half a
    period out of phase is the opposite of itself — which is the healthy result.
    """
    x = np.asarray(signal, dtype=float)
    lag = int(round(period_s * fps / divisor))
    if lag < 1 or lag >= x.size:
        raise ValueError(
            f"lag {lag} does not fit a signal of {x.size} samples")
    return _pearson(x[:-lag], x[lag:])


def repeatability(signal: Sequence[float], fps: float,
                  period_s: float) -> float:
    """Mean correlation between consecutive revolutions.

    A low score means the MECHANISM is not repeating, so no window read off the
    profile would be trustworthy — a different failure from the period being
    wrong, and one that no amount of better analysis can rescue.
    """
    x = np.asarray(signal, dtype=float)
    seg = int(round(period_s * fps))
    if seg < 1:
        raise ValueError("period is shorter than one frame")
    count = x.size // seg
    if count < 2:
        raise ValueError(
            f"need at least two full revolutions, clip holds {count}")
    segments = [x[i * seg:(i + 1) * seg] for i in range(count)]
    pairs = [_pearson(segments[i], segments[i + 1]) for i in range(count - 1)]
    return float(np.mean(pairs))


def closures_per_revolution(closure_interval_s: float, revolution_s: float,
                            max_residual: float = 0.10) -> dict:
    """The Part 0 answer: how many index closures happen per revolution.

    Deliberately a ratio of two DURATIONS rather than a comparison of
    timestamps. The trace's clock and the video's clock never have to be
    aligned, which removes the entire class of sync error that the LED, the
    beep, and the homing anchor were each proposed to solve. What survives is
    arithmetic: if the switch fires every 2.7s and the bird takes 8.1s to come
    back round, it fires three times a revolution.

    `confident` means the closure count is trustworthy: the mean interval
    produces a whole number, so k evenly divides the period. It does NOT mean
    the individual gaps are even. Counter-example: closures spaced [1, 2, 5]s
    repeating have mean 2.667s, ratio 3.04, k=3, residual 0.04, confident=True
    — yet the gaps are manifestly uneven. Taking the mean is the right way to
    COUNT, and the count is right, but says nothing about spacing.

    `confident` is False when the ratio is not near a whole number, meaning the
    mean interval does not describe a clean count — stop there and look at
    `classify_intervals` from nigel_api.tracelog, which detects whether the
    individual gaps are uniform, patterned, or irregular. That distinction
    matters because phase recovery depends on it: an uneven pattern is a KEY
    that identifies which closure you are on (good outcome), where an even one
    leaves phase knowable only modulo 1/k (ambiguous outcome).

    `max_residual` is an absolute distance from a whole number in the range
    [0, 0.5], not relative to k. A relative threshold would saturate and disable
    confidence precisely where it matters: at high k, where the closure count
    is large enough to show uneven spacing but undetectable by a relativity-scaled
    gate. This is the third piece of plausible-but-wrong reasoning to surface
    in this module.
    """
    if closure_interval_s <= 0 or revolution_s <= 0:
        raise ValueError("durations must be positive")
    ratio = revolution_s / closure_interval_s
    k = max(1, int(round(ratio)))
    residual = abs(ratio - k)
    return {
        "k": k,
        "ratio": ratio,
        "residual": residual,
        "confident": residual <= max_residual,
    }


def revolution_multiple(signal: Sequence[float], fps: float, period_s: float,
                        max_multiple: int = 4,
                        lead_margin: float = 0.004,
                        spread_margin: float = 0.002,
                        confidence_floor: float = 0.90) -> dict:
    """Which multiple of `period_s` is one full revolution.

    `recover_period` returns the signal's FUNDAMENTAL — the shortest strong
    periodicity. On a cam with several similar lobes per revolution that is one
    lobe, not one revolution, and every downstream number is then wrong by that
    factor. `self_similarity` cannot catch it: it is evaluated at the recovered
    period itself, so it asks whether the fundamental repeats at half the
    fundamental, and the answer is always no. Measured across every multi-lobe
    profile it returns −0.96 to −1.00 — a gate that is silent when the answer is
    wrong, and which fires only on strongly unequal lobes where the answer was
    already right.

    So this compares the profile against itself at 1×, 2×, 3×, 4× the recovered
    period and asks which lag it agrees with BEST. UNBIASED correlation, unlike
    `recover_period`'s biased peak search: the triangular taper is what makes
    the fundamental win a peak search, and here that is exactly the thumb on the
    scale we must not have — we are comparing candidate multiples, not hunting a
    peak.

    Three outcomes, and the third is the point:

    * A multiple beats 1× by more than `lead_margin` — that multiple is the
      revolution. Works down to about 3% variation in lobe height.
    * 1× wins — the recovered period already IS the revolution.
    * `ambiguous` — the scores cannot be separated. Two causes, both real:
      perfectly identical lobes (a cam with N identical lobes turning once is
      INDISTINGUISHABLE from one lobe turning N times, from video alone — that
      is a theorem, not a limitation to engineer around), or a signal too noisy
      to resolve the difference (`confidence_floor`). Measured: at 0.15 noise
      against unit lobes, the 3% asymmetry vanishes entirely and the scores
      invert. An earlier draft returned multiple=1 there — the confident wrong
      answer this whole module exists to avoid.

    An ambiguous result is not a failure of the take. It means the count cannot
    be settled from video, and needs a physical mark on the cam.
    """
    x = np.asarray(signal, dtype=float)
    scores = []
    for m in range(1, max_multiple + 1):
        lag = int(round(period_s * m * fps))
        if lag < 1 or lag >= x.size:
            break
        scores.append(_pearson(x[:-lag], x[lag:]))
    if len(scores) < 2:
        raise ValueError(
            f"signal is too short to compare multiples of {period_s:.3f}s — "
            f"film at least {max_multiple + 1} revolutions")

    best = int(np.argmax(scores))
    lead = scores[best] - scores[0]
    spread = max(scores) - min(scores)

    # Ambiguous on either cause: nothing separates the multiples, or nothing
    # correlates well enough for the separation to mean anything.
    ambiguous = spread < spread_margin or max(scores) < confidence_floor

    multiple = best + 1 if (lead > lead_margin and not ambiguous) else 1
    return {
        "multiple": multiple,
        "revolution_s": period_s * multiple,
        "scores": scores,
        "ambiguous": ambiguous,
    }
