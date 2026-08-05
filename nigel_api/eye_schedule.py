"""Choosing when Nigel blinks while he is talking.

A bird that never blinks through a 133-second demo reads as dead. The silences
between clauses are where a real blink lands, and they are already known: the
beak timeline is built from a smoothed open/closed envelope, and the closed
runs ARE the silences. This module turns those runs into blink offsets.

Pure by design — plain lists in, plain floats out, no clock and no hardware.
Placement accuracy is what makes or breaks the effect, so it is worth being
able to test it exhaustively without a bird.

Measured on demo/*.wav: interior silences >= 600 ms occur about 4.3 times per
utterance, and a counted blink at PWM 150 is ~100-150 ms of lid motion, so a
600 ms gap carries roughly 450 ms of slack against WiFi jitter.
"""

import random as _random


def plan_blink_schedule(states, window_ms, *, gap_min_ms=600, spacing_ms=1500,
                        chance=0.7, rng=None, edge_guard_s=0.15):
    """Blink offsets in seconds from t=0, ascending.

    Args:
        states: per-window booleans, True = beak open. This must be the
            SMOOTHED states used to build the beak timeline, not the raw
            envelope — smoothing bridges short gaps, and a "silence" the
            smoother already merged into an open run is not silent on the bird.
        window_ms: width of one state window (audio.WINDOW_MS).
        gap_min_ms: shortest silence that may carry a blink.
        spacing_ms: minimum time between two ACCEPTED blinks.
        chance: probability of taking an otherwise-eligible gap, so the
            rhythm is not metronomic.
        rng: random source, for deterministic tests.
        edge_guard_s: leading/trailing silence to ignore. Lead-in and tail are
            not pauses in speech; a blink there punctuates nothing.

    Returns:
        List of offsets in seconds, ascending. Empty when nothing qualifies.
    """
    if not states or window_ms <= 0:
        return []

    rng = rng or _random
    duration_s = len(states) * window_ms / 1000.0

    # Closed runs = silences. Only runs that both open and close inside the
    # audio count; a trailing run has no following speech to punctuate.
    gaps = []
    run_start = None
    for i, is_open in enumerate(states):
        t = i * window_ms / 1000.0
        if not is_open and run_start is None:
            run_start = t
        elif is_open and run_start is not None:
            gaps.append((run_start, t))
            run_start = None

    out = []
    last_taken = float("-inf")
    for start, end in gaps:
        if start < edge_guard_s or end > duration_s - edge_guard_s:
            continue
        if (end - start) * 1000.0 < gap_min_ms:
            continue
        mid = (start + end) / 2.0
        # Spacing is measured from the last ACCEPTED blink, not the last
        # eligible gap — otherwise a chance-rejected gap would suppress its
        # neighbour too and the real rate would fall below `chance`.
        if (mid - last_taken) * 1000.0 < spacing_ms:
            continue
        if rng.random() >= chance:
            continue
        out.append(round(mid, 3))
        last_taken = mid

    return out
