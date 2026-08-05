"""Parser for the firmware's `limit:trace` edge ring.

The trace is the only microsecond-resolution view of the index switch, which
makes it the instrument for the question in
docs/superpowers/specs/2026-08-01-body-gesture-fidelity-design.md: does the cam
switch fire once per revolution, or several times?

Two things here are load-bearing rather than defensive:

* OVERFLOW IS NOT A WARNING, IT IS A DISQUALIFICATION. The ring holds 64 edges
  and discards the OLDEST on wrap, so an overflowed trace is missing precisely
  the earliest part of the run. The reply carries `n=<kept> of <total>`; when
  those disagree the take is short enough to redo, and redoing it is always
  cheaper than reasoning about a truncated one.

* CHATTER AND SEPARATE CLOSURES LOOK IDENTICAL UNTIL YOU COALESCE. The ISR
  records raw, undebounced edges deliberately — the eye subsystem learned that a
  debounce long enough to reject chatter also hides a sub-3ms pulse entirely. So
  the raw edges arrive here, and this module decides. Mean edges per closure of
  2.0 is a clean contact; anything higher is bouncing. That distinction decides
  whether a multi-closure finding is a firmware debounce fix or a mechanical
  design problem, and they are not remotely the same project.
"""

import re
from typing import Dict, List, Tuple

CLOSED = 0
"""Level of a closed contact. The switch pulls to GND, so closed reads LOW."""

COALESCE_US = 500_000
"""Window for merging raw edges into one contact event, in microseconds.

This must span an entire CONTACT, not merely a bounce. The cam holds the switch
closed for a long dwell — measured 2026-08-01 at 72-75ms forward and 101-109ms
backward — with microsecond bounce at the make edge and again at the break edge.
A window shorter than the dwell splits every revolution into two events: the
make and the break.

500ms is the value BODY_CAM_CALIBRATION.md §8 prescribes, chosen to sit above
the widest closure (109ms) and far below the shortest revolution (2.460s,
forward at PWM 255). Both margins are better than 4x.

⚠ THIS CONSTANT HAS BEEN WRONG TWICE, THE SAME WAY BOTH TIMES. The original
analysis grouped at 10ms and reported a period of 0.079s instead of 6.146s — off
by 78x and internally consistent enough to look plausible. This module then
shipped with 5000 (5ms), justified as "matches the firmware's own 5ms debounce
default". That justification is the trap: the firmware's debounce decides when a
LEVEL has held long enough to be believed, and runs on live samples; this window
has to bridge a whole contact in a post-hoc edge list. They are different
quantities that happen to share a name. The 5ms default made a 2026-08-01 take
report 12 closures for 6 real revolutions, and made a perfectly uniform trace
classify as "irregular".

The firmware is NOT affected and never was: `limitTask()` calls `onIndex()` only
on the debounced falling edge, so a break-edge bounce cannot register as an
index. Verified on the bench — a 6-revolution run advanced `indexCount` by
exactly 6. Any fix here is host-side analysis only."""

Edge = Tuple[int, int]

_HEADER = re.compile(r"n=(\d+)\s+of\s+(\d+)")
_EDGE = re.compile(r"\+(\d+):([01])")


def parse_trace(reply: str) -> Dict:
    """Turn a `limit:trace` reply into cumulative-microsecond edges.

    The firmware emits DELTAS ("+0:0 +3000:1 ..."), oldest first, with the first
    entry always "+0". Cumulative offsets are what every downstream calculation
    wants, so the running sum happens once, here.
    """
    header = _HEADER.search(reply or "")
    if not header:
        raise ValueError(f"not a limit:trace reply: {reply!r}")
    kept, total = int(header.group(1)), int(header.group(2))

    edges: List[Edge] = []
    us = 0
    for delta, level in _EDGE.findall(reply):
        us += int(delta)
        edges.append((us, int(level)))

    if len(edges) != kept:
        raise ValueError(
            f"header says {kept} edges, found {len(edges)} — truncated reply?")

    return {
        "kept": kept,
        "total": total,
        "overflowed": total > kept,
        "edges": edges,
    }


def _closure_groups(edges: List[Edge], coalesce_us: int) -> List[List[int]]:
    """Falling edges grouped into contact events.

    A group extends while falling edges keep arriving within `coalesce_us` of
    the previous one, so a long bounce does not split into two events merely
    because it outlasted the window measured from its first edge.
    """
    groups: List[List[int]] = []
    last = None
    for us, level in edges:
        if level != CLOSED:
            continue
        if last is None or us - last > coalesce_us:
            groups.append([us])
        else:
            groups[-1].append(us)
        last = us
    return groups


def closures(edges: List[Edge], coalesce_us: int = COALESCE_US) -> List[int]:
    """Microsecond offset of each contact event, timed at its FIRST edge.

    First rather than last because the first edge is when the cam actually
    reached the switch; the rest of the group is the contact arguing with
    itself — including the break edge ~80ms later, which is the same contact
    ending rather than a new one. See COALESCE_US.
    """
    return [group[0] for group in _closure_groups(edges, coalesce_us)]


def edges_per_closure(edges: List[Edge], coalesce_us: int = COALESCE_US) -> float:
    """Mean RAW edges per contact event. 2.0 is clean; more is chatter.

    Counts every edge in the trace, not just falling ones, because a clean pass
    is exactly one fall and one rise.

    Expect this to report chatter on the bench bird, and do not loosen the
    threshold to silence it. Under the old 5ms window the 2026-08-01 forward
    take scored 2.08 — apparently pristine — because the inflated group count
    was the divisor. Grouped correctly the same take scores ~4.2, which is the
    honest number: the contact really does bounce a couple of extra times at
    each edge.
    """
    groups = _closure_groups(edges, coalesce_us)
    if not groups:
        return 0.0
    return len(edges) / len(groups)


def intervals_s(closure_us: List[int]) -> List[float]:
    """Gaps between consecutive closures, in seconds."""
    return [(b - a) / 1e6 for a, b in zip(closure_us, closure_us[1:])]


def _within(values: List[float], tolerance: float) -> bool:
    """True when every value sits within `tolerance` of the group mean."""
    if not values:
        return False
    mean = sum(values) / len(values)
    if mean <= 0:
        return False
    return all(abs(v - mean) / mean <= tolerance for v in values)


def classify_intervals(intervals: List[float], tolerance: float = 0.15) -> str:
    """Describe the closure rhythm — the finding that decides the next project.

    Uniform intervals are the WORST case despite looking tidiest: evenly spaced
    closures are mutually indistinguishable, so phase would only ever be
    knowable modulo 1/k. A repeating pattern of UNEVEN intervals is far better
    news, because the pattern is a key — the sequence of gaps identifies which
    closure you are sitting on, exactly as an absolute encoder does.
    """
    if len(intervals) < 2:
        return "insufficient"
    if _within(intervals, tolerance):
        return "uniform"
    for k in (2, 3, 4):
        if len(intervals) < 2 * k:
            continue
        groups = [intervals[i::k] for i in range(k)]
        if all(_within(g, tolerance) for g in groups):
            return f"patterned-{k}"
    return "irregular"
