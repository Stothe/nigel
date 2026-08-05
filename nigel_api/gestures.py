"""Gesture scheduling for Nigel's idle presence.

Turns the calibrated vocabulary in `bodycam` into something that reads as alive
rather than as a machine ticking. Kept separate from `bodycam` because that
module is pure kinematics — measured periods and phase arithmetic — while this
one owns taste: what happens when, and how often.

The design premise, from watching what the old code actually did: the idle
daemon fired blind timed runs at random PWM for random durations, so whenever
Nigel flapped or bowed it was an ACCIDENT — the cam happened to pass through a
gesture window. Nothing knew where the cam was. Intent is the whole improvement.

Three mechanisms, in order of how much they matter:

1. BEATS. A beat is 1-3 gestures in quick succession from one decision, then a
   long quiet interval. Clustering is the single biggest naturalism lever:
   animals alternate stillness with bursts, and evenly-spaced single gestures
   read as a tic no matter how random the choice.
2. COOLDOWNS. A gesture cannot recur inside its cooldown, so the same movement
   never lands twice in a row even when its weight is high.
3. WEIGHTS. Which gesture, biased per mode.
"""

import random
import time
from typing import Callable, Dict, List, Optional, Tuple

import math

from .bodycam import (
    GESTURES,
    gesture_duration_ms,
    gesture_entry_phase,
    phase_distance,
)


def _signed_span(name: str) -> float:
    """Phase change a gesture produces: positive forward, negative backward.

    Backward gestures move the cam the other way, so their contribution to the
    running position estimate has to be subtracted, not added.
    """
    direction, lo, hi, _desc = GESTURES[name]
    span = hi - lo
    return span if direction == "forward" else -span


class GestureScheduler:
    """Chooses gestures for one mode. Owns no I/O — callers execute the plan.

    Deliberately free of the network and of asyncio so it can be tested with a
    seeded RNG and a fake clock. The daemon supplies both.
    """

    def __init__(
        self,
        weights: Dict[str, float],
        cooldown_s: float = 45.0,
        beat_size_max: int = 3,
        beat_gap_range: Tuple[float, float] = (0.4, 1.2),
        pwm_range: Tuple[int, int] = (100, 200),
        travel_scale: float = 0.25,
        rng: Optional[random.Random] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        unknown = set(weights) - set(GESTURES)
        if unknown:
            raise KeyError(f"unknown gestures in weights: {sorted(unknown)}")
        if not weights or all(w <= 0 for w in weights.values()):
            raise ValueError("weights must contain at least one positive entry")
        if beat_size_max < 1:
            raise ValueError("beat_size_max must be >= 1")
        self.weights = {k: float(v) for k, v in weights.items() if v > 0}
        self.cooldown_s = float(cooldown_s)
        self.beat_size_max = int(beat_size_max)
        self.beat_gap_range = beat_gap_range
        lo, hi = pwm_range
        if lo > hi:
            raise ValueError("pwm_range must be (min, max)")
        self.pwm_range = (int(lo), int(hi))
        if travel_scale <= 0:
            raise ValueError("travel_scale must be positive")
        self.travel_scale = float(travel_scale)
        self._rng = rng or random.Random()
        self._clock = clock
        self._last_fired: Dict[str, float] = {}

    def pick_pwm(self) -> int:
        """One speed per beat, so the whole movement has a single character.

        Shared between the approach travel and the gesture deliberately: a fast
        commute into a slow bow reads as two unrelated events rather than one
        intention. Speed is the only expressive axis this mechanism has — the
        phase windows are fixed, so a bow at 120 takes 1536ms and the same bow at
        255 snaps over in 615ms. Same movement, different mood.
        """
        lo, hi = self.pwm_range
        return lo if lo == hi else self._rng.randint(lo, hi)

    # ── selection ─────────────────────────────────────────────────────────
    def _available(self) -> Dict[str, float]:
        now = self._clock()
        return {
            name: w for name, w in self.weights.items()
            if now - self._last_fired.get(name, -1e9) >= self.cooldown_s
        }

    def choose(self, current_phase: Optional[float] = None,
               exclude: Optional[set] = None) -> Optional[str]:
        """One gesture, or None if everything is cooling down.

        Returning None is meaningful rather than an error: a beat that finds
        nothing available simply becomes a quieter beat, which is preferable to
        overriding a cooldown and repeating a movement.

        When `current_phase` is known, configured weights are multiplied by a
        proximity factor so gestures reachable soon are strongly preferred. This
        is the fix for the real complaint: measured over a 37-minute idle run,
        **70% of all motion time was repositioning travel, not gesture** — a flap
        is 492ms of wing movement behind ~3.1s of commute, 14% signal. Choosing a
        gesture and then driving to it is what caused that. Choosing among what
        is already close does not.

        Proximity decays exponentially rather than picking strictly the nearest,
        which would be deterministic and destroy variety.
        """
        pool = self._available()
        if exclude:
            pool = {k: v for k, v in pool.items() if k not in exclude}
        if not pool:
            return None
        names = list(pool)
        weights = [pool[n] for n in names]
        if current_phase is not None:
            weights = [
                w * math.exp(-phase_distance(current_phase,
                                             gesture_entry_phase(n))
                             / self.travel_scale)
                for w, n in zip(weights, names)
            ]
            if not any(w > 0 for w in weights):
                weights = [pool[n] for n in names]
        pick = self._rng.choices(names, weights=weights, k=1)[0]
        self._last_fired[pick] = self._clock()
        return pick

    def next_beat(self, current_phase: Optional[float] = None) -> List[Tuple[str, float]]:
        """A beat: [(gesture, gap_before_next_seconds), ...].

        Beat size is biased small — a single gesture is the common case and
        clusters are the exception. Uniform sizing would make every beat a
        flurry, which reads as agitation rather than life.
        """
        size = self._weighted_beat_size()
        beat: List[Tuple[str, float]] = []
        phase = current_phase
        # A beat is one intention, so it never repeats a gesture inside itself
        # even when cooldowns would allow it — flap/bow/flap reads as a stutter
        # rather than as a thought.
        used: set = set()
        for i in range(size):
            name = self.choose(phase, exclude=used)
            if name is None:
                break
            used.add(name)
            # Within a beat, the next choice is made from where this gesture
            # ENDS, not from where the beat started — otherwise the second
            # gesture of a beat gets picked for proximity to a phase the cam has
            # already left, reintroducing the commute the first choice avoided.
            if phase is not None:
                phase = (gesture_entry_phase(name)
                         + _signed_span(name)) % 1.0
            gap = 0.0 if i == size - 1 else self._rng.uniform(*self.beat_gap_range)
            beat.append((name, gap))
        return beat

    def _weighted_beat_size(self) -> int:
        """1 is common, 2 occasional, 3+ rare."""
        r = self._rng.random()
        if r < 0.62 or self.beat_size_max == 1:
            return 1
        if r < 0.90 or self.beat_size_max == 2:
            return 2
        return min(3, self.beat_size_max)

    # ── introspection, for tuning against vague feedback ──────────────────
    def beat_duration_ms(self, beat: List[Tuple[str, float]], pwm: int) -> int:
        """Total motion + gap time for a beat, excluding repositioning travel."""
        total = 0
        for name, gap in beat:
            total += gesture_duration_ms(name, pwm)
            total += int(gap * 1000)
        return total

    def describe(self, beat: List[Tuple[str, float]]) -> str:
        """One-line summary for the gesture log.

        Exists because feedback on this arrives as "looked twitchy" rather than
        as timestamps. Without a record of what actually fired, a vague report
        cannot be mapped back to a knob.
        """
        if not beat:
            return "beat: (nothing available, all cooling down)"
        parts = []
        for name, gap in beat:
            parts.append(name if gap == 0 else f"{name}+{gap:.1f}s")
        return "beat: " + " ".join(parts)
