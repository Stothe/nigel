"""Pure analysis layer for the body-motion repeatability harness.

Turns firmware replies into numbers. Nothing here touches hardware, so all of it
is testable without a bird — which matters because this is where a harness goes
wrong in ways that still look like data. A bounce burst read as several
revolutions halves every period; a phase straddling the wrap point inflates a
standard deviation by two orders of magnitude. Both produce plausible output.

The measurement itself is `home_ms`: the firmware times its own homing run, so
the number carries no network jitter and no host scheduling. A home from phase
q travels (1-q) of a revolution, so q = 1 - home_ms/period.

See docs/superpowers/specs/2026-07-31-body-motion-repeatability-design.md and
docs/electronics/BODY_CAM_CALIBRATION.md.
"""
from __future__ import annotations

import re
import statistics
from typing import Dict, List, Optional, Sequence, Tuple

# One edge token from `limit:trace`: "+<delta_us>:<level>".
_EDGE_RE = re.compile(r"\+(\d+):([01])\b")
_KV_RE = re.compile(r"(\w+)=(\S+)")

# Edges closer together than this collapse into a single contact.
#
# The window has to span the widest closure and still sit well inside the
# shortest revolution. The index closure occupies ~1.6% of a revolution
# (BODY_CAM_CALIBRATION §4): ~130ms at PWM 100, ~39ms at PWM 255. The shortest
# revolution is 2.46s. 200ms clears the widest closure with margin and is 8% of
# the shortest revolution, so it can never merge two genuine cam passes.
DEFAULT_BOUNCE_US = 200_000


def parse_trace(reply: str) -> List[Tuple[int, int]]:
    """Absolute (microseconds, level) edges from a `limit:trace` reply.

    The firmware emits deltas, oldest first, with the first entry as "+0". The
    header ("trace n=3 of 97") is skipped by the token shape rather than by
    position, so a firmware field addition cannot shift the parse.
    """
    out: List[Tuple[int, int]] = []
    now = 0
    for delta, level in _EDGE_RE.findall(reply):
        now += int(delta)
        out.append((now, int(level)))
    return out


def group_contacts(edges: Sequence[Tuple[int, int]],
                   bounce_us: int = DEFAULT_BOUNCE_US) -> List[int]:
    """Contact instants, one per cam pass, in microseconds.

    `limit:trace` is a RAW ISR ring — the debouncing in `limitTask()` shapes the
    logical state, not the trace. Motor brush EMI sprays edges onto the switch
    line (SWITCHES_AND_MOTION_PRIMITIVES.md), so intervals must be taken between
    contact groups rather than between raw edges.

    A group is timed from its first LOW edge: with INPUT_PULLUP a closed contact
    pulls the pin down, so the falling edge is the cam arriving. Groups that
    never go LOW never saw a closure and are dropped as noise.
    """
    if not edges:
        return []

    contacts: List[int] = []
    group: List[Tuple[int, int]] = [edges[0]]

    def close(g: List[Tuple[int, int]]) -> None:
        for when, level in g:
            if level == 0:
                contacts.append(when)
                return

    for edge in edges[1:]:
        if edge[0] - group[-1][0] > bounce_us:
            close(group)
            group = [edge]
        else:
            group.append(edge)
    close(group)
    return contacts


def revolution_intervals(contacts: Sequence[int]) -> List[float]:
    """Seconds between successive contacts. One revolution each."""
    return [(b - a) / 1e6 for a, b in zip(contacts, contacts[1:])]


def phase_from_home_ms(home_ms: float, period_s: float) -> float:
    """Where the cam was parked, from the firmware's timing of the home that
    left it.

    Deliberately NOT wrapped into [0, 1). Homing a full revolution overshoots by
    the homing move's own spin-up (~40ms), which reads as a slightly negative
    phase. Wrapping that to ~0.993 would put repeats of the same park on
    opposite sides of the circle, and their standard deviation — the metric this
    harness exists to report — would come out near 0.5 instead of near 0.002.
    Comparison against a target goes through circular_error instead.
    """
    if period_s <= 0:
        raise ValueError("period must be positive")
    return 1.0 - (home_ms / 1000.0) / period_s


def circular_error(measured: float, target: float) -> float:
    """Signed distance from target to measured, the short way round, in
    [-0.5, 0.5)."""
    return (measured - target + 0.5) % 1.0 - 0.5


def summarize(values: Sequence[float]) -> Dict[str, Optional[float]]:
    """mean / sd / spread / n. Absent numbers stay None rather than becoming 0,
    so a missing measurement can never be mistaken for a good one."""
    vals = list(values)
    if not vals:
        return {"n": 0, "mean": None, "sd": None, "spread": None}
    return {
        "n": len(vals),
        "mean": statistics.fmean(vals),
        "sd": statistics.stdev(vals) if len(vals) > 1 else None,
        "spread": max(vals) - min(vals),
    }


def summarize_phases(values: Sequence[float],
                     target: float) -> Dict[str, Optional[float]]:
    """Statistics on phases, computed as errors against `target`.

    Working in error space is what makes this correct across the wrap point: a
    cluster at 0.99/0.005 is tight, and only becomes a 0.5-wide spread if you
    average the raw phases.
    """
    errors = [circular_error(v, target) for v in values]
    stats = summarize(errors)
    return {
        "n": stats["n"],
        "mean_error": stats["mean"],
        "sd": stats["sd"],
        "spread": stats["spread"],
    }


def trend(values: Sequence[float]) -> Optional[float]:
    """Net drift from first to last sample, or None if there is nothing to
    compare.

    Exists because a *mean* hides the failure this harness most needs to see. A
    warming motor's period falls steadily while it runs; averaged, that reads as
    a healthy number with slightly wide scatter, and only the ordered sequence
    shows it walking in one direction. Any open-loop timed run is calibrated
    against a period, so a period that drifts makes the same command travel a
    different distance depending on how long the bird has been moving.
    """
    vals = list(values)
    if len(vals) < 2:
        return None
    return vals[-1] - vals[0]


def flag_high_variance(intervals: Sequence[float],
                       sd_limit: float) -> Optional[str]:
    """Describe why a period sample is untrustworthy, or None if it is fine.

    BODY_CAM_CALIBRATION §1 recorded backward at PWM 120 and 255 with standard
    deviations an order of magnitude worse than their neighbours — a missed or
    doubled closure rather than noise. PWM 255 still behaves that way: a
    2026-08-01 re-measurement got 6-15 edges per contact and lost closures
    outright, which is why bodycam.BACKWARD_RATIO stops at 210 and clamps.

    Flagging beats averaging: a harness that absorbs that failure mode converts
    a detectable fault into a plausible number.
    """
    vals = list(intervals)
    if len(vals) < 2:
        return f"only {len(vals)} interval(s) — too few to judge"
    sd = statistics.stdev(vals)
    if sd > sd_limit:
        return (f"sd {sd:.3f}s exceeds {sd_limit:.3f}s — "
                "likely a missed or doubled closure, not noise")
    return None


def check_band(name: str, value: Optional[float],
               limit: float) -> Dict[str, object]:
    """Pass if `value` is at or under `limit`.

    A missing value fails. A harness that reports absent measurements as passes
    is claiming health it never observed.
    """
    return {
        "name": name,
        "value": value,
        "limit": limit,
        "pass": value is not None and value <= limit,
    }


def check_relative(name: str, value: Optional[float], baseline: float,
                   tol: float) -> Dict[str, object]:
    """Pass if `value` is within a fractional `tol` of `baseline`."""
    if value is None or baseline == 0:
        rel = None
        ok = False
    else:
        rel = abs(value - baseline) / abs(baseline)
        ok = rel <= tol
    return {
        "name": name,
        "value": value,
        "baseline": baseline,
        "rel_error": rel,
        "tol": tol,
        "pass": ok,
    }


def predicted_landing(name: str) -> float:
    """Where a gesture should leave the cam, in FORWARD phase coordinates.

    Forward gestures advance by their span; backward gestures retreat by it. The
    sign is the whole content of this function, and getting it wrong would make
    every backward gesture (`look_around`, `duck`) report a landing error of
    twice its span while the bird was in fact behaving correctly — a harness
    fault indistinguishable, from the outside, from a real regression.

    Backward gestures' lo/hi are backward-phases, so their entry is already
    converted by bodycam.gesture_entry_phase; only the direction of travel from
    there is decided here.
    """
    from . import bodycam

    direction = bodycam.GESTURES[name][0]
    entry = bodycam.gesture_entry_phase(name)
    span = bodycam.gesture_span_phase(name)
    step = span if direction == "forward" else -span
    return (entry + step) % 1.0


def parse_odo(reply: str) -> Dict[str, str]:
    """key=value tokens from a `body:odo` or `limit:status` reply.

    Unknown keys pass through, so firmware field additions do not break this.
    """
    return dict(_KV_RE.findall(reply or ""))
