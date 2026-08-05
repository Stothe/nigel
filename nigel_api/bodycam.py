"""Body-cam pose and gesture vocabulary for Nigel's `motor1`.

The ESP32 owns the mechanism (homing, odometry, precisely-timed runs) and this
module owns the meaning. Phase is the unit of position: a fraction of one cam
revolution measured forward from the index switch, in [0.0, 1.0).

Phase is stored rather than milliseconds because the revolution period changes
with PWM *and* direction, so a millisecond table breaks the first time the speed
does. See docs/electronics/BODY_CAM_CALIBRATION.md for the measurements and
their provenance.

Two mechanical facts shape everything here:

1. The cam is DIRECTIONAL. Forward drives the wings and a full-body bow;
   backward drives head articulation and barely touches the wings (44px of
   wingspan travel forward versus 5px backward). Direction is therefore part of
   a pose's identity, never merely the shorter route to an angle.

2. Gestures are INTERVALS, not points. The cam plays a choreographed sequence,
   so a phase *value* is just wherever you froze mid-movement. Parking at the
   peak of the wing lift shows raised wings; the movement is the traversal.
"""

from typing import Dict, List, Tuple

# ── Measured revolution periods, seconds ───────────────────────────────────
# Method: firmware limit:trace closure intervals (micros() timestamps).
# Backward at PWM 120 and 255 are deliberately ABSENT: their standard deviation
# was an order of magnitude worse than neighbouring points (0.649 and 0.266
# against ~0.005), almost certainly a missed or doubled closure. Interpolating
# from the three clean backward points beats trusting two bad ones.
PERIOD_FORWARD: Dict[int, float] = {
    100: 8.131,
    110: 7.051,
    120: 6.146,
    150: 4.544,
    180: 3.660,
    210: 3.056,
    255: 2.460,
}

BACKWARD_RATIO: Dict[int, float] = {
    100: 1.109,
    120: 1.071,
    150: 1.041,
    180: 1.032,
    210: 1.025,
}
"""Backward period as a multiple of forward, per PWM. Measured 2026-08-01.

Backward is ALWAYS slower, and by far more than the 1.014 scalar this replaced
— 10.9% at PWM 100, where gestures are slowest and the error is worst. The
dependence on PWM is real: three rounds per point agreed to under 2%, and the
curve falls monotonically with duty.

**Why a ratio and not a backward period table.** Absolute periods do not hold
still between sessions: measured 2026-08-01 against the 2026-07-26 forward
table, PWM 100 ran 3.4% fast and PWM 150 ran 1.0% slow — inconsistent even in
sign, so no stored absolute is right for long. That drift is already corrected
per-session by DaemonManager._measure_period, which times one homing revolution
and carries the result as `scale`. But homing only runs FORWARD (firmware
`limit:home`), so a forward-measured scale cannot correct a stored backward
absolute — the two would drift apart. Deriving backward as forward x ratio puts
both directions under the one measurement the daemon can actually make.

That works because the ratio is the stable part. Two independent sweeps on
2026-08-01, with different thermal histories, both measured PWM 150 and agreed
to 1.2% — against the 9.4% error the old scalar carried at PWM 100.

**The old table's ratios were confounded, not merely stale.** §1's backward
points (150/180/210, 2026-07-26) give ratios 1.019/1.013/1.010, uniformly
1.45-1.87% below today's. A near-constant offset across three PWMs is a method
difference, not drift: sweeping all-forward-then-all-backward lets the
mechanism warm up (~1.5-3%, §6c) during the backward half, biasing the ratio
low. These numbers come from round-major sweeps with the direction order
reversed on alternate rounds, which cancels that.

⚠ This is a FULL-REVOLUTION average. Cam load varies with angle and a gesture
spans as little as 0.08 of a revolution, so the ratio inside a stroke window
may differ. One index pulse per revolution is the only position feedback there
is, so sub-revolution speed is not measurable on this hardware. See
BODY_CAM_CALIBRATION.md §6e for the end-to-end drift check that bounds the
residual.
"""

MIN_PWM = 100
"""Lowest PWM with a measured period. The table now reaches down to 100
(8.131s +/- 0.044 forward), which matters more than it looks: clamping to the
old 120 floor would have assumed 6.146s at PWM 100, a 32% error, so every
travel command would have under-travelled by roughly a quarter of its target.

Below 100 is unvalidated — not known to stall, just unmeasured. The beak motor's
measured floor is 155 (NigelConfig.beak_pwm_min), so the body cam being usable at
100 is a property of this mechanism rather than a general rule."""


def _interpolate(table: Dict[int, float], pwm: int) -> float:
    """Linear interpolation within a PWM-keyed table, clamped at both ends.

    Clamping rather than extrapolating: both tables bend (period x pwm falls
    from 737 to 627; the backward ratio flattens as duty rises), so a straight
    line drawn past the last measured point diverges from the mechanism.
    """
    points = sorted(table.items())
    if pwm <= points[0][0]:
        return points[0][1]
    if pwm >= points[-1][0]:
        return points[-1][1]
    for (p0, v0), (p1, v1) in zip(points, points[1:]):
        if p0 <= pwm <= p1:
            return v0 + (v1 - v0) * (pwm - p0) / (p1 - p0)
    raise AssertionError("unreachable: bracketing above is exhaustive")


def period_for(direction: str, pwm: int, scale: float = 1.0) -> float:
    """Seconds per cam revolution at the given direction and PWM.

    Linear interpolation between measured points. Deliberately NOT a 1/pwm
    model: `period × pwm` falls from 737 to 627 across the range, so speed rises
    faster than linearly with duty and a hyperbola would be wrong at the ends.

    Only forward is tabulated. Backward is forward x BACKWARD_RATIO[pwm], so
    both directions ride the one correction the daemon can measure — see that
    table's note for why a stored backward period drifts out of reach of it.

    `scale` corrects the whole table by a factor measured on the live bird.
    The table is a snapshot from 2026-07-26, and the mechanism does not hold
    still: measured on 2026-07-31 the forward period at PWM 120 was ~5.96s
    against the table's 6.146 — 3% fast — with a further ~1.5% of warm-up drift
    within a session. That error is harmless on a gesture span of 0.08 rev and
    serious on a commute of up to a full revolution, which is what open-loop
    repositioning does. A caller that has measured the period passes the ratio
    here rather than editing the table, because the table is the cold-bird
    reference and the ratio is today's condition.
    """
    if direction not in ("forward", "backward"):
        raise ValueError(f"direction must be forward or backward, got {direction!r}")
    if pwm <= 0:
        raise ValueError("pwm must be positive")

    base = _interpolate(PERIOD_FORWARD, pwm)
    if direction == "backward":
        base *= _interpolate(BACKWARD_RATIO, pwm)
    return base * scale


def phase_to_ms(phase: float, direction: str, pwm: int,
                scale: float = 1.0) -> int:
    """Milliseconds of travel to advance `phase` of a revolution."""
    if not 0.0 <= phase < 1.0:
        raise ValueError(f"phase must be in [0.0, 1.0), got {phase}")
    return int(round(phase * period_for(direction, pwm, scale) * 1000))


# ── Poses: a cam angle you can park at ────────────────────────────────────
# `confidence` is not decoration. "eye" means a human looked at the parked bird
# and named it; "measured" means it is an inference from silhouette geometry.
# One label already had to be corrected after a look (turn_away was measured as
# pure yaw and turned out to be a head turn AND a body lean), so the distinction
# earns its place.
Pose = Tuple[str, float, str, str]

POSES: Dict[str, Pose] = {
    "home":          ("forward",  0.00,  "eye",      "upright, head straight"),
    "wings_up":      ("forward",  0.08,  "measured", "wings raised, olive underwing showing"),
    "bow":           ("forward",  0.35,  "measured", "deep forward bow, head down"),
    "look_right":    ("backward", 0.35,  "measured", "head turned one way, raised"),
    "turn_away":     ("backward", 0.475, "eye",      "head turned the other way and raised; body leans slightly too"),
    "head_down":     ("backward", 0.75,  "measured", "head at its lowest"),
}


# ── Gesture return ratios: how much longer the way back takes ─────────────
# Keyed by gesture, then PWM. Measured, not derived — see the note below.
GESTURE_RETURN_RATIO: Dict[str, Dict[int, float]] = {}
"""Return-leg duration as a multiple of the outbound leg, per gesture and PWM.

BACKWARD_RATIO is the wrong tool for this and was tried first. It is a
FULL-REVOLUTION average, and a gesture is not a revolution: measured
2026-08-01 at PWM 100, the cam leaves the index at 0.165 phase/s forward and
decays to the 0.123 revolution average as the wings load, a 35% swing. A flap
lives at 0.04-0.12, entirely inside that fast, steep region. Timing its return
leg with the revolution ratio (1.109) over-returned by 0.090 phase across six
cycles — worse than the equal-legs bug it replaced, which drifted +0.056.

So this ratio is a LOCAL property of one window at one speed, and the only
honest way to get it is to measure the thing itself: drive N cycles, recover
the true end phase with `limit:home`, and solve for the return duration that
leaves net drift at zero.

An unmeasured gesture gets 1.0 — equal legs, exactly today's behaviour. That is
deliberately not an extrapolation: guessing from BACKWARD_RATIO is the mistake
this table exists to record, and equal legs is at least a known quantity.

⚠ Open-loop repetition has a noise floor regardless. Forward stroke travel
varied 25.8% run-to-run at 328ms and 4.3% at 656ms (backward: under 1%), so
even a perfect ratio leaves a repeated flap wandering a couple of hundredths of
phase. See BODY_CAM_CALIBRATION.md §6e.
"""


def return_ratio(gesture: str, pwm: int) -> float:
    """Return-leg multiplier for a gesture at a PWM; 1.0 when unmeasured."""
    table = GESTURE_RETURN_RATIO.get(gesture)
    return _interpolate(table, pwm) if table else 1.0


FLOURISH_PWM = (120, 255)
FLOURISH_REPEATS = (1, 4)
FLOURISH_SPAN = (0.05, 0.14)
"""Bounds for a randomised body flourish: speed, repeat count, stroke width.

These are ranges rather than calibrated points on purpose, and the reason is a
negative result worth keeping.

The cam cannot flap the wings. Wingspan across the lift window runs 304-314-331
-342-307 px against a ~300 px baseline (§6a) — 14% at the very peak, and 5 px
in reverse. That is the most wing motion the mechanism has, at any speed, on
any traversal. The same rotation also drives body tilt and head articulation,
which dominate perception, so every traversal reads as small wing movement plus
head nods. Confirmed by eye on 2026-08-01 across fast oscillation, slow spaced
passes, and whole revolutions; §6b had flagged the risk and left it open.

So repeated body motion is a FLOURISH, not a countable wing flap, and precision
buys nothing here — nobody can see which phase it landed on. Randomising reads
as alive; hitting 0.08 exactly does not. Everything measured about drift and
return-leg timing is still in §6e, but it is documentation now, not a control
input.

Repeats start at 1, not 0: whether to move at all belongs to the scheduler,
which has weights and cooldowns for it. A gesture that silently does nothing is
just hard to debug.
"""


# ── Gestures: a traversal that produces a movement ────────────────────────
# (direction, start_phase, end_phase, description)
Gesture = Tuple[str, float, float, str]

GESTURES: Dict[str, Gesture] = {
    "flourish":   ("forward",  0.04, 0.12,  "small wing movement with head nods; NOT a wing flap — see FLOURISH_PWM"),
    "bow":        ("forward",  0.225, 0.475, "lean forward and rise again"),
    "look_around": ("backward", 0.20, 0.525, "head yaw sweep, one side to the other"),
    "duck":       ("backward", 0.60, 0.80,  "drop the head low"),
}


def plan_pose(name: str, pwm: int = 120) -> List[str]:
    """Commands to park at a named pose, homing first for a clean reference.

    Homing costs up to a full revolution, but coast is negligible (bias under
    0.01 phase) and repeatability is 0.002 phase, so a homed open-loop run lands
    where commanded. Not homing would accumulate error for no real saving.
    """
    if name not in POSES:
        raise KeyError(f"unknown pose {name!r}; known: {sorted(POSES)}")
    direction, phase, _conf, _desc = POSES[name]
    cmds = [f"limit:home:{pwm}"]
    ms = phase_to_ms(phase, direction, pwm)
    if ms > 0:
        cmds.append(f"body:run:{direction}:{pwm}:{ms}")
    return cmds


def plan_gesture(name: str, pwm: int = 120, repeat: int = 1) -> List[str]:
    """Commands to perform a named gesture `repeat` times.

    A repeat drives back to the start phase between passes. That works because
    the one-way linkage re-engages cleanly — a forward pass after a backward one
    reproduced the wing lift at full amplitude (peak 178 versus 178, duty 9.6%
    versus 9.4%).

    ⚠ Host-driven repetition is SLOW: measured 0.36-0.39 Hz, limited by TCP
    round trips rather than the mechanism, whose half-stroke is only ~490ms at
    PWM 120. Realistic repetition needs a firmware-side oscillation primitive,
    exactly as the beak needed a timeline instead of per-command round trips.
    """
    if name not in GESTURES:
        raise KeyError(f"unknown gesture {name!r}; known: {sorted(GESTURES)}")
    if repeat < 1:
        raise ValueError("repeat must be >= 1")
    direction, lo, hi, _desc = GESTURES[name]
    back = "backward" if direction == "forward" else "forward"
    # The return leg needs its OWN duration: the two directions cross the same
    # phase at different speeds, so reusing the outbound length leaves every
    # cycle short and walks the window off the movement it was measured on.
    # The multiplier is measured per gesture, NOT taken from the revolution
    # period — see GESTURE_RETURN_RATIO for why that substitution fails.
    span_ms = phase_to_ms(hi - lo, direction, pwm)
    back_ms = int(round(span_ms * return_ratio(name, pwm)))

    cmds = [f"limit:home:{pwm}"]
    lead = phase_to_ms(lo, direction, pwm)
    if lead > 0:
        cmds.append(f"body:run:{direction}:{pwm}:{lead}")
    for i in range(repeat):
        cmds.append(f"body:run:{direction}:{pwm}:{span_ms}")
        if i < repeat - 1:
            cmds.append(f"body:run:{back}:{pwm}:{back_ms}")
    return cmds


def gesture_entry_phase(name: str) -> float:
    """Where a gesture begins, in FORWARD phase coordinates.

    Backward gestures' lo/hi are backward-phases — "ran backward p of a
    revolution from the index" — which is how they were measured. Net
    displacement is -p, so the equivalent forward coordinate is (1-p) mod 1.

    This conversion is not cosmetic. Treating a backward gesture's `lo` as a
    forward phase starts it a long way from the intended angle and traverses a
    different cam range than the one that was characterised. `look_around` was
    doing exactly that: entering at 0.20 instead of 0.80.
    """
    direction, lo, _hi, _desc = GESTURES[name]
    return lo if direction == "forward" else (1.0 - lo) % 1.0


def gesture_span_phase(name: str) -> float:
    """How much of a revolution the gesture traverses, always positive."""
    _direction, lo, hi, _desc = GESTURES[name]
    return hi - lo


def phase_distance(current: float, target: float) -> float:
    """Forward-only distance from `current` to `target`, in [0, 1).

    Forward-only because reversing to reach a nearer angle would engage the head
    instead of the wings — direction is semantic on this mechanism, not merely
    the short way round.
    """
    return (target - current) % 1.0


def fields_from_odo(odo: str) -> Dict[str, str]:
    """key=value tokens from a `body:odo` reply. Unknown keys pass through, so
    a firmware field addition cannot break the parse."""
    fields = {}
    for tok in (odo or "").replace("OK:", "").split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            fields[k] = v
    return fields


def phase_from_odo(odo: str, scale: float = 1.0) -> float | None:
    """Current cam phase, read straight out of a `body:odo` reply.

    The firmware zeroes its odometer AT the index, so phase is just net
    displacement since then. No host-side tracker is needed — and therefore
    nothing can drift out of sync with the firmware, which a mirrored estimate
    inevitably would.

    Returns None when phase is genuinely unknown: `index=0` means the cam has
    never crossed the switch since boot, so there is no reference to measure
    from. Callers must home in that case rather than assume 0.0.
    """
    fields = fields_from_odo(odo)
    try:
        if int(fields.get("index", "0")) == 0:
            return None
        fwd = int(fields["fwd_ms"])
        bwd = int(fields["bwd_ms"])
        pwm = max(1, int(fields.get("pwm", "120")))
    except (KeyError, ValueError):
        return None
    # Reported pwm is 0 while stopped; the odometry was accrued at whatever
    # speed was used, so fall back to the common idle speed rather than
    # dividing by a period for pwm=0.
    if pwm < MIN_PWM:
        pwm = 120
    net = fwd / (period_for("forward", pwm, scale) * 1000) \
        - bwd / (period_for("backward", pwm, scale) * 1000)
    return net % 1.0


def travel_ms_to(current: float, target: float, pwm: int = 120,
                 scale: float = 1.0) -> int:
    """Forward travel to get from `current` phase to `target`.

    Always forward, never the "shorter" backward route. Backward engages a
    different actuator family (head instead of wings), so reversing to save time
    would move the wrong body part — direction is semantic here, not geometric.

    A long haul is acceptable: the travel passes through the intervening
    gestures, so it reads as the bird moving through its cycle rather than as
    dead repositioning. That is how the original toy worked.
    """
    delta = (target - current) % 1.0
    return phase_to_ms(delta, "forward", pwm, scale) if delta > 0 else 0


def gesture_duration_ms(name: str, pwm: int = 120, repeat: int = 1) -> int:
    """Travel time for a gesture, EXCLUDING the initial home and any host
    round-trip overhead. Useful for scheduling against audio."""
    direction, lo, hi, _desc = GESTURES[name]
    span = phase_to_ms(hi - lo, direction, pwm)
    return span * (2 * repeat - 1)
