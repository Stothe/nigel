# Body Cam Calibration — Measured Results

Squawkers McCaw body/wing motor (`motor1`), driven by an ESP32 replacement board.
Companion to `SQUAWKERS_LIMIT_SWITCH_INTEL.md`, which covers the leg/index switch itself.

## Provenance

Every number below carries its conditions, because a measurement without them can never be
published later — only re-measured.

| | |
|---|---|
| Bird | dev bird (bench), **not** the production bird |
| Board | `esp-1`, GPIO 33 = index switch, GPIO 2 = marker LED |
| Firmware | `nigel_esp32_production.ino` as of commit following `56e55e5` |
| Date | 2026-07-26, evening |
| Debounce | 5 ms |
| Instruments | firmware `limit:trace` (`micros()` edge ring), firmware `home_ms`, and a 1920×1080/30fps phone video |

Nothing here is assumed to transfer to another Squawkers unit. Production ran multiple years
under at least two market names and no source documents whether the mechanism changed.

---

## 1. Revolution period vs PWM and direction

Method: `limit:reset`, run continuously, then read `limit:trace` and take intervals between
index closures. Trace timestamps are `micros()` on the ESP32, so this is independent of host
timing and of network jitter.

| PWM | forward (s) | sd | backward (s) | sd | backward/forward |
|---|---|---|---|---|---|
| 120 | **6.146** | 0.033 | 5.810 | 0.649 ⚠ | 0.945 |
| 150 | **4.544** | 0.021 | 4.631 | 0.004 | 1.019 |
| 180 | **3.660** | 0.003 | 3.707 | 0.010 | 1.013 |
| 210 | **3.056** | 0.002 | 3.087 | 0.003 | 1.010 |
| 255 | **2.460** | 0.003 | 2.327 | 0.266 ⚠ | 0.946 |

⚠ Backward at 120 and 255 have sd an order of magnitude worse than their neighbours and are
almost certainly contaminated by a missed or doubled closure. **Do not use those two.** The
three clean backward points (150/180/210) are the trustworthy ones.

**Direction asymmetry is real but small.** On the three reliable pairs, backward runs
**1.0–1.9% slower** than forward, consistently. The design's assumption that the two directions
might differ is confirmed; the magnitude is modest — at phase 0.5 it is a 30–60 ms error — but it
is systematic, not noise, so the period table stays keyed by direction.

**Do not model period as proportional to 1/PWM.** `period × pwm` is not constant:

```
120 → 737    150 → 682    180 → 659    210 → 642    255 → 627
```

Speed rises faster than linearly with duty, as a DC motor with friction does. Interpolate within
the measured table; do not extrapolate a hyperbola.

### Cross-validation

Forward at PWM 120 was measured three independent ways:

| method | result |
|---|---|
| `limit:trace` closure intervals | 6.146 s ± 0.033 |
| phone video, LED flash intervals over 4 revolutions | 6.092 s ± 0.049 |
| `home_ms` homing a full revolution from the index | 6.150, 6.223 s |

All within 0.9%. Two of these share no hardware path with each other (video vs. firmware clock),
so the agreement is meaningful rather than circular.

---

## 2. Park repeatability and coast

Method: home, run `p × period` forward, then home again and read the firmware-timed `home_ms`.
A home from phase *q* travels `(1−q)` of a revolution, so `q_eff = 1 − home_ms/period` recovers
where the cam actually stopped. Four repeats at each of three phases.

| commanded p | p_eff mean | sd | spread | bias |
|---|---|---|---|---|
| 0.25 | 0.242 | 0.0020 | 0.0047 | −0.008 |
| 0.50 | 0.509 | 0.0020 | 0.0052 | +0.009 |
| 0.75 | 0.755 | 0.0016 | 0.0042 | +0.005 |

**Repeatability: sd = 0.002 phase = 12 ms = 0.7° of cam rotation.** That supports roughly 84
distinguishable positions per revolution at 3-sd spacing — far finer than the pose vocabulary
needs. Positional precision is not a limiting factor for this mechanism.

**Coast is negligible.** Bias is under 0.01 phase and scattered in sign, so it is measurement
noise around zero rather than a systematic overrun. Combined with spin-up of only ~40 ms
(inferred from `home_ms` exceeding the true period by that much when homing a full revolution),
open-loop timed runs land where commanded.

This **refuted a hypothesis worth recording**: a parked position that looked wrong was blamed on
coast, and it wasn't. The observation was correct and the model was wrong — the gesture window
was simply narrower than assumed. See §3.

Caveat: `home_ms` includes the homing move's own spin-up, so `p_eff` is biased low by roughly
`spinup/period` (~0.007). The **spread** is unbiased, and the spread is what bounds pose
resolution.

---

## 3. Gesture and pose map

Method: 12 positions, each homed first then run to a target phase, each held with a
self-identifying pause length, all captured in one continuous phone video. Frames extracted at
each pause midpoint and measured.

Two metrics proved reliable — `top_row` (highest saturated pixel, a head-pitch proxy) and
silhouette width at a fixed row (wingspan). A third, total saturated area, tracks pitch too.

| phase | top_row | wingspan@y380 | what it is |
|---|---|---|---|
| 0.00 | — | — | **upright, head straight** — home/index, confirmed by eye |
| 0.05 | 48 | **310** | **wings raised**, olive underwing exposed — peak spread |
| 0.10 | 46 | 282 | wings already dropping |
| 0.175 | 42 | 266 | wings down, upright |
| 0.225 | 62 | 274 | bow beginning |
| 0.30 | **98** | 272 | **deep forward bow** |
| 0.40 | **98** | 326 | deep bow held |
| 0.475 | 64 | 274 | rising from bow |
| 0.55 | 44 | 278 | upright again |
| 0.625–0.95 | 38–52 | 268–278 | upright, wings down — long quiet stretch |

So per revolution: **a narrow wing lift near phase 0.05, a forward bow spanning 0.225–0.475
(deepest 0.30–0.40), and roughly 40% of the cycle sitting quietly upright.**

The wing lift is **narrow** — see the take-2 fine sweep below, which supersedes the peak estimate
above.

### Take 2 — fine forward sweep, 0.02 resolution

Same method, front-lit against a dark backdrop, 8 positions at 0.02 spacing.

| phase | 0.02 | 0.04 | 0.06 | **0.08** | 0.10 | 0.12 | 0.15 |
|---|---|---|---|---|---|---|---|
| wingspan (px) | 304 | 314 | 331 | **342** | 307 | 300 | 298 |
| olive underwing (px) | 6673 | 6275 | 7013 | **7291** | 6878 | 6871 | 6586 |

**The lift peaks at phase 0.08**, not 0.05, and collapses back to baseline (~300) by 0.10. Take 1
sampled only 0.05 and 0.10, caught the rising edge, and mistook it for the peak. Baseline is
298–307; the lift adds ~44 px, about 15%.

This also **resolved a standing discrepancy**: a parked position at phase 0.100 was reported by
eye as "wings not up", which contradicted the take-1 reading. At 0.10 the wingspan is 307 against
a 298–307 baseline — the wings genuinely are down. The direct observation was right twice over;
the sampling was too coarse to show why. Coast was blamed and was innocent.

**Flap window: 0.04–0.12**, centred on the peak. (Earlier guidance of 0.0–0.08 was based on the
wrong peak.)

### Take 2 — backward direction: the wings are FORWARD-ONLY

Nine positions across the backward revolution, PWM 150.

| bwd phase | 0.05 | 0.10 | 0.175 | 0.25 | 0.35 | 0.475 | 0.60 | 0.75 | 0.90 |
|---|---|---|---|---|---|---|---|---|---|
| wingspan | 299 | 300 | 299 | 296 | 298 | 301 | 301 | 300 | 300 |
| top_row | 45 | 45 | 31 | 22 | 43 | 23 | 51 | 59 | 48 |
| neck x-centroid | 165 | 165 | 164 | 188 | 185 | 107 | 147 | 184 | 173 |

**Backward wingspan range is 5 px** (296–301) against forward's 44 px lift. That is noise. The
wings never rise in reverse, at any phase.

This **confirms the cam architecture claim** — reversing direction genuinely engages a different
actuator, rather than replaying the same gestures backwards. Consequences:

- The wing vocabulary is **forward-only**. Half the search space disappears.
- Backward is not redundant: `top_row` spans 22–59 and the neck centroid swings 80 px, a lateral
  excursion forward never produced. So backward drives head/body orientation.
- `(direction, phase)` remains the right pose key, and direction is load-bearing rather than
  merely the shorter route to an angle.

Confidence: the wing claim is strong (5 px vs 44 px is not a marginal call). The *character* of
the backward gesture is weaker — `neck x-centroid` is a proxy I invented, and it can be confounded
by head pitch changing which pixels fall in the sampled band. Worth one look by eye to name
properly rather than inferring from a proxy.

### Decoding pitfall — off-by-one from a marker artifact

Still-period counts initially matched perfectly (8 before the divider, 9 after) which looked like
proof of alignment. It wasn't: one of those 8 was a **start-marker artifact**, and phase 0.00 was
never detected at all, because at phase 0.00 the run length is 0 ms so its pause merges with the
homing stop. Re-deriving from the divider (uniquely 10.3 s) exposed the shift.

The tell that confirmed it: the three 400 ms marker stutters total 1200 ms ≈ phase 0.195, and that
frame showed a forward-tilted head — precisely where the bow begins. A matching count is not
alignment; anchor on a landmark that cannot be confused with anything else.

### Open questions

- An earlier motion profile (different camera) showed bursts at phases 0.625 and 0.85 that the
  12-position sheet does not resolve into any visible pose change. Either they are small motions
  below the metrics' sensitivity, or artifacts. Unresolved.
- The 12-position sampling cannot see gestures narrower than its spacing. A finer sweep across
  0.0–0.15 would pin the wing-lift boundaries properly.
- Backward-direction poses are entirely unmeasured. Direction selects which actuator the cam
  engages, so the backward half of the vocabulary is still unknown.

---

## 4. Homing robustness and the flap primitive

**Homing: 12 of 12 consecutive homes succeeded**, no timeouts. `home_ms` mean 5727, sd 157
(min 5620, max 6232 — the single outlier is the first, from a cold start at an unknown phase;
the other eleven sit within ~40 ms of each other).

That run doubles as an end-to-end validation of the open-loop model. Each home departed from
phase 0.065 (a 400 ms nudge off the index at PWM 120), so it should take
`0.935 × 6.146 = 5747 ms`. Measured mean was **5727 ms — 0.3% off**. Period, odometry and
homing all agree.

### Flap windows

The wing lift is narrow and centred near phase 0.05, so oscillating across it flaps the wings
without traversing the revolution. Two windows tested, 6 cycles each:

| window | index crossings | odometry |
|---|---|---|
| 0.00–0.08 | **10** (~2 per cycle) | resets mid-flap |
| 0.02–0.10 | **0** | accumulates cleanly |

The index closure occupies ~1.6% of a revolution starting at phase 0, so a window anchored at 0.0
crosses the switch on every stroke. Not harmful — it re-syncs position for free — but it zeroes
the odometer mid-gesture, so anything tracking position must expect it. **Prefer 0.02–0.10** for
tidy bookkeeping.

Odometry accounting on the clean window was exact: `fwd_ms=3075`, `bwd_ms=2952`. Six half-strokes
of 492 ms is 2952, plus the 123 ms positioning run to reach phase 0.02 gives 3075. To the
millisecond.

### ⚠ Host-driven flapping is too slow, for a familiar reason

Measured flap rate was **0.36–0.39 Hz (~2.6 s per flap)** — nowhere near birdlike. The mechanism
is not the limit; the half-stroke is only 492 ms of travel. The limit is **host round-trip
overhead**: two TCP commands plus settling per cycle.

This is the same lesson the beak already taught this project. Per-command round trips could not
keep up with speech, so the host now uploads a whole timeline and the ESP32 runs it off its own
clock. **A usable flap needs the same treatment** — a firmware-side oscillation primitive
(`body:flap:<lo>:<hi>:<pwm>:<cycles>` or similar), not a host loop.

Even with zero host overhead, PWM 120 caps a 0.08-phase half-stroke at ~1 Hz. Faster flapping
also wants higher PWM: at 255 the period is 2.460 s, so the same window is ~197 ms per
half-stroke, allowing roughly 2.5 Hz. Both changes are needed together.

---

## 5. Take 3 — hysteresis, and a correction to §4

Three segments in one take, deliberately with **no forward homing between them** (the take-2
confound was that every observation was preceded by forward travel through the bow, so motion
attributed to backward may have been the homing move).

| segment | wingspan base | peak | rise | frames in lift |
|---|---|---|---|---|
| forward, 3 rev | 148.6 | 178.4 | +29.8 | 9.4% |
| backward, 1.5 rev | 148.0 | 171.0 | +23.0 | **1.6%** |
| forward, after backward | 149.0 | 178.0 | +29.0 | 9.6% |

**The one-way linkage re-engages cleanly.** Segment 3 reproduces segment 1 almost exactly (peak
178 both, duty 9.6% vs 9.4%), so driving backward does not degrade subsequent forward positioning.
Forward-only positioning is safe.

**Wing lift is forward-DOMINANT, not forward-exclusive.** Backward produces a brief partial
excursion: +23 instead of +30, lasting 1.6% of the cycle instead of 9.4%. §4's "the wings never
rise in reverse" was too strong.

This also **reconciles take 2 with take 3** rather than contradicting it. Take 2 sampled nine
*parked* positions; at 1.6% duty the chance any of them lands on a brief excursion is ~14%.
Missing it was the expected outcome. **Static sampling is blind to short events** — a method
limit, not a mechanism difference.

Mechanically this fits a directional cam follower: driven backward the follower is shoved partway
up the lobe and slips off abruptly, rather than riding smoothly up and over as it does forward.

### ⚠ CORRECTION: backward DOES move the bird

At one point during this session it was claimed that "backward rotates the cam but doesn't
actuate anything." **That was wrong.** Body-motion metrics on take 3:

| segment | top_row range | area swing |
|---|---|---|
| forward, 3 rev | 51 | 27.9% |
| **backward, 1.5 rev** | **31** | **7.5%** |
| forward, after backward | 36 | 27.1% |
| still (control) | **1** | **0.7%** |

31 rows of travel against 1 for a stationary control is unambiguous motion. Backward runs at
roughly a quarter of forward's amplitude, but it is not inert.

How the error happened, because it is worth not repeating: take 2 had **already measured**
backward body motion (`top_row` 22–59) and reported it. A single negative eyeball observation
during one run then displaced that measurement, and the conclusion swung from "moves the body,
not the wings" to "does nothing." Two distinct claims — *wingspan* (genuinely small in reverse)
and *the whole bird moving* (not small) — got conflated, and the broader one was asserted.

**One anecdote should not overturn a measurement. It should trigger a better measurement.**

---

## 6. Gesture vocabulary

Four metrics, each calibration-free geometry on the saturated silhouette. Colour segmentation of
the beak was abandoned: the cream window blinds and the tan beak have nearly identical warmth
(R−B of 33 vs 30), so no warm-tone threshold separates them.

| metric | tracks | forward range (0.02–0.15) | backward range (0.05–0.90) |
|---|---|---|---|
| wingspan | wings | **44** | 5 |
| top_row | pitch | 3 | **37** |
| x-centroid | yaw | 8 px | **27 px** |
| L/R asymmetry | yaw | 7 pp | **13 pp** |

**The directions divide cleanly: forward drives wings and body, backward drives head articulation.**
Backward yaw traces a coherent arc — neutral at 0.05–0.175 (cx 206), right at 0.25 (212), hard
left at 0.475–0.60 (189 → 184.6), back to neutral by 0.75 — combined with pitch.

| name | direction | phase | confidence |
|---|---|---|---|
| `home` | — | 0.00 | **confirmed by eye** — upright, head straight |
| `wings_up` | forward | 0.08 | **strong** — 44px wingspan rise, two takes |
| `bow` | forward | 0.30–0.40 | **strong** — top_row drops 60px (take 1) |
| `look_up` | backward | 0.25 | moderate — top_row 22, yaw near neutral |
| `look_up_away` | backward | 0.475 | moderate — top_row 23, cx 189 |
| `turn_away` | backward | 0.60 | **confirmed by eye** — see below |
| `head_down` | backward | 0.75 | moderate — top_row 59 |

### The yaw metric cannot separate head-turn from body-lean — and both happen

x-centroid measures the whole silhouette, so a head turn and a sideways body lean are
indistinguishable to it. Parked at backward 0.60 and checked by eye, the answer was **both**:
"his head is turned slightly and he's leaned slightly."

So `turn_away` is a **combined head-turn plus body-lean**, and the amplitude is *subtle* — "slightly"
on both counts, consistent with 27px of centroid shift on a ~200px silhouette. Do not expect a
dramatic look-away; it reads as a small glance-and-shift.

This is why the metric names in this document describe *what was measured*, not what it means. Any
gesture label here that is not marked "confirmed by eye" is an inference from geometry and could be
mis-named the same way.


### Take 5 — tongue fiducial: the head turn dominates the lean, 3.3:1

Steve's idea, and the one that worked after three failed head trackers. With the beak pulsed open
the red/pink tongue is a fiducial rigidly attached to the head; the blue collar gives the body
reference, so tongue-minus-collar separates head turn from body lean.

**The tongue must be isolated by G-B balance, not by redness alone.** Measured tongue colour is
R152 G75 B70 -- redness 77, and critically green within 5 of blue. A redness-only threshold fails
twice: at >28 it admits every warm pixel (baseline 3548 px, signal buried), and even at >55 the
orange wires near the head stay lit, because orange also has high redness. Requiring
`|G-B| < 16` rejects the wires (green well above blue) and keeps the tongue. Median count then
drops from 3548 to 2, and all 13 beak-open events resolve with durations within 0.25s of commanded.

| bwd phase | tongue_x (head) | collar_x (body) | head - body | tongue_y |
|---|---|---|---|---|
| 0.00 | 300 | 272 | +28 | 140 |
| 0.10 | 303 | 272 | +32 | 139 |
| 0.20 | 313 | 277 | +36 | 124 |
| 0.25 | 345 | 289 | +56 | 122 |
| 0.30 | 344 | 278 | +66 | 135 |
| 0.35 | 349 | 276 | **+73** | 139 |
| 0.425 | 236 | 261 | -25 | 125 |
| 0.475 | 215 | 251 | **-36** | **120** |
| 0.525 | 226 | 249 | -22 | 126 |
| 0.75 | 307 | 273 | +34 | **186** |
| 0.85 | 318 | 270 | +48 | 148 |

**Head travel 134px against body travel 40px -- the head turn dominates the lean about 3.3:1.**
(Excluding the k8 / phase 0.60 event, whose 15.9s tongue-visible duration against 2.8s commanded
marks it unreliable. Including it would read 235px and overstate the result.)

Yaw traces a coherent sweep: near-neutral at 0.0-0.20, one way to +73 at 0.35, crossing sharply to
-36 at 0.475, returning by 0.75. `tongue_y` independently reproduces the pitch pattern measured
from the wide shot by a different instrument -- head highest at 0.475 and 0.25, lowest at 0.75.

So `turn_away` is confirmed as head-turn-dominant with a secondary lean, and the earlier eyeball
report ("head turned slightly and leaned slightly") was correct in both components.

**Two limits worth carrying forward.** Tongue visibility depends on head yaw -- at phase 0.675 the
open beak faced away and the tongue was occluded (0.13s, peak 60: effectively a miss), so the
fiducial is unreliable at extreme angles. And encoding position by beak-open *duration* was a
mistake in the first attempt: duration also sets how far the beak travels, so the label and the
mechanism's state were conflated. Use a fixed open duration and encode position separately.

---

## 6b. Repetition rate changes what a gesture IS

Oscillating across a phase window rather than passing through it once produces a
*different perceived motion from the same window*. Confirmed by eye on the bench.

| window | pwm | stroke | rate | reads as |
|---|---|---|---|---|
| 0.04–0.12 | 255 | 197 ms | 1.67 Hz | **bounce** — whole body, not wings |
| 0.22–0.48 | 150 | 1181 ms | 0.40 Hz | slow body sway |
| 0.60–0.80 | 150 | 909 ms | 0.49 Hz | (unnamed) |

**The window measured as the wing lift reads as a BOUNCE when oscillated fast.**
Single forward pass through 0.04–0.12 raises the wings — wingspan +44 px, peak at
phase 0.08, measured across two takes. But repeated rapidly, the same window
produces a whole-body bounce and the wing motion is not what the eye picks up.

Mechanically unsurprising in hindsight: the cam drives wings *and* body tilt on
one rotation, so a small fast oscillation shakes the whole bird, and the body
displacement dominates perception over a 15% change in wingspan.

The lesson for naming: **a gesture's label describes a measured cam range plus a
traversal pattern, not an appearance.** "flap" is accurate for one pass and
misleading for twenty. Both are legitimate gestures from the same window; they
need separate names.

Worth stating plainly: no one has yet confirmed by eye that a single pass reads
as a visible wing flap. The wingspan measurement is solid, but "visible to a
person across a bar" is a different claim than "+44 px in a silhouette", and only
the first one matters for a bar-top animatronic.

---

## 6e. Repeated gestures: three failed fixes and one negative result — 2026-08-01

Bench bird `esp-1`, daemon parked. Phase recovered **physically** via `limit:home`
(forward travel back to the index), never `phase_from_odo` — that divides by the
period model under test and would have confirmed whatever it was told.

### The verdict, first

**The cam cannot flap the wings, so "flap N times" was never achievable.**
Wingspan across the lift window is 304/314/331/**342**/307 px against a ~300 px
baseline (§6a) — 14% at the peak, 5 px in reverse. That is the whole range the
mechanism has, at any speed, on any traversal. The same rotation drives body
tilt and head articulation, which dominate perception, so every traversal reads
as *small wing movement plus head nods*.

Confirmed by eye 2026-08-01 across three traversals: 8 fast oscillations at PWM
255, 6 slow spaced passes at 150, and 4 whole forward revolutions at 200. All
three read the same way. §6b flagged this risk and left it open ("no one has yet
confirmed by eye that a single pass reads as a visible wing flap"); it is now
closed, negatively.

Repeated body motion is therefore a **flourish**, not a countable wing flap.
Precision buys no appearance, so `flap_burst` randomises speed, stroke width and
repeat count instead of chasing a phase.

### The real defect, which was fixed and is still worth having

`plan_gesture`, `oscillate` and `flap_burst` each timed the backward return leg
with the FORWARD stroke length. Backward crosses the window more slowly, so
every cycle came up short and the stroke walked forward — measured **+0.056
phase over six flaps at PWM 100**, most of the 0.08-wide window.

### Three corrections that failed, and why

| attempt | result | why it failed |
|---|---|---|
| return leg timed by `BACKWARD_RATIO` | **-0.090** phase — worse than the bug | the ratio is a full-revolution average |
| per-gesture return ratio, solved from a 1.00/1.10 bracket | no root at any PWM | drift barely responds to return duration |
| clamp repeated flapping to PWM >= 200 | +0.05 at 200; only 255 held | and 255 is the regime §6b calls a "bounce" |

The first failed because **the period model does not describe a sub-revolution
stroke.** Forward leaves the index at 0.165 phase/s and decays to the 0.123
full-revolution average as the wings load — a 35% swing — and the flap window
sits in that fast, steep region:

| run length | 328 ms | 656 ms | 1312 ms | 2624 ms | full-rev avg |
|---|---|---|---|---|---|
| forward (phase/s) | 0.165 | 0.148 | 0.133 | 0.122 | 0.123 |
| backward (phase/s) | 0.122 | 0.105 | 0.107 | 0.119 | 0.111 |

Forward stroke travel also varies **25.8% run-to-run at 328 ms** (4.3% at 656 ms);
backward is repeatable to under 1%. That scatter alone bounds open-loop repeated
motion at roughly ±0.02 phase however well calibrated.

### Drift is speed-dependent and saturates

Net drift after N out-and-back cycles, equal legs, mean of two runs:

| pwm | 1 | 2 | 4 | 8 |
|---|---|---|---|---|
| 100 | +0.026 | +0.041 | +0.070 | **+0.091** |
| 150 | +0.008 | +0.032 | +0.045 | +0.152 (spread 0.19) |
| 255 | +0.005 | +0.015 | +0.026 | **+0.023** |

At 255 it stops growing — eight cycles land no further out than four. This is
recorded because it is true, **not** because anything acts on it: the clamp it
motivated was reverted when the negative result above made phase precision
pointless.

### Two harness traps that cost a full run each

**`limit:home` races the end of a timed run.** A timed run stops motor1 through
the ordinary motor-command path, which aborts any homing in flight
(`nigel_esp32_production.ino:1973`) and returns `home_result=aborted`. Sleeping
a fixed interval loses this race intermittently — poll for `timed_run=no` first.

**Retrying an aborted home silently corrupts the period.** `home_ms` is only one
revolution if the cam started ON the index; a retry re-homes from wherever it
stopped. One calibration read T as 2.36 s against a true ~8.2 s, making every
derived number in that block nonsense. Validate T against the table before using it.

---
## 6c. The period table does not stay true — measured 2026-07-31

Bench bird `esp-1`, five days after the §1 table was taken, via `bin/bodycheck`.

**Forward at PWM 120 now runs ~5.96 s against the table's 6.146 — 3% fast.** Eight
back-to-back measurements, each 4 revolutions off `limit:trace`:

| # | rest before | mean period (s) |
|---|---|---|
| 0–5 | none | 5.980, 5.969, 5.999, 5.977, 5.941, 5.912 |
| 6 | 120 s | 5.948 |
| 7 | none | 5.939 |

Two effects, and they are separable. A **persistent offset** of ~3% against the
table, and a **warm-up drift** of ~1.5% within a session — the period falls
steadily while the bird runs and partially recovers over a two-minute rest. An
earlier run the same evening, taken when the bird had been sitting, measured
6.155 (cold) and drifted to 6.109 across a single 25-second run.

So a single constant cannot describe this mechanism. §2's conclusion that
**open-loop timed runs land where commanded** still holds exactly — park
repeatability re-measured at sd 0.0020, identical to §2 — but only when the
period used to compute the command is today's, not the table's.

### Why this mattered more than 3% sounds

`_run_gesture` used the table for both its phase estimate and its travel times.
Three percent is nothing across a gesture's 0.08-revolution span, and it is
0.03 phase across a commute of a full revolution — which is what forward-only
repositioning takes. Measured, before the fix:

| | |
|---|---|
| commute spread (same gesture, 3 start phases) | **0.0345 phase** |
| time drift (same start, round to round) | 0.0008 phase |
| park repeatability, same session | 0.0027 phase |

The gesture landed in a different place depending on where it started, by ten
times the primitive's own precision. Sampling round-major is what separated
these two: a single ordered sweep confounds commute distance with elapsed time.

### The fix, and the measurement that confirmed it

A home issued while the cam is **already on the index** travels exactly one
revolution, so the firmware's own `home_ms` is the period. That is the same
cross-check §1 ran against video and `limit:trace`, where all three agreed to
0.9%. The daemon now does this once at startup and carries the ratio against
the table as a scale.

> **Caveat added after Part 0 opened** (see the body-gesture-fidelity design
> spec): §1's video method measured LED flash intervals, and the LED fires on
> index closure — so it shares the one-closure-per-revolution premise with
> `limit:trace` and `home_ms` rather than checking it independently. The 0.9%
> agreement above is real about the three methods' clocks. It says nothing
> about whether a "revolution" here is one cam turn or a fraction of one.

| | before | after |
|---|---|---|
| commute spread | 0.0345 | **0.0049** |
| max landing error | 0.0373 | **0.0176** |
| park sd | 0.0027 | 0.0020 |

**The table is now the cold reference and the shape of the PWM curve; the scale
is measured live.** Do not "fix" the table by editing 6.146 to 5.96 — the next
session would be wrong in the other direction.

Re-check with `bin/bodycheck` (quick pass, ~2 min, `esp-2` by default since the
2026-08-01 board swap — this mechanism went to production, so a true re-check
now needs `--host esp-1.local --allow-production` on a parked daemon).

---

## 6d. The index switch fires ONCE per revolution — measured 2026-08-01

Bench bird `esp-1`, PWM 100, six revolutions commanded in each direction. Method: a
continuous run captured simultaneously as a `limit:trace` edge ring and a 1920×1080/30 fps
video, then compared **by duration, never by timestamp** — the video yields seconds per
revolution, the trace yields seconds per closure, and their ratio is the answer. Nothing
needs to be synchronised, which is why no LED, beep, or homing marker appears anywhere in
the protocol. (`limit:home` is excluded deliberately: it is the behaviour under suspicion,
so it cannot also appear in the instrument.)

Revolutions were counted off the video's moving-pixel signal by locating burst onsets, not
by autocorrelation. Three separate attempts to *infer* the revolution count from the signal
produced confident wrong answers; counting is trivial and was the right answer from the start.

| direction | video cycle | trace closure interval | closures / revolution |
|---|---|---|---|
| forward | 7.6668 s (n=5, sd 0.0237) | 7.6813 s (n=6, sd 0.0348) | **0.9981** |
| backward | 8.5868 s (n=5, sd 0.0604) | 8.5666 s (n=5, sd 0.0522) | **1.0024** |

**One closure per revolution, both directions**, within 0.25%. Phase is therefore
unambiguous and `phase_from_odo`, `plan_pose`, and §1–§6c all stand as written.

(The trace figures here are the corrected ones. The first pass at this table used
the 5 ms grouping described below and read 7.6205 / 8.5464, giving ratios of
1.0061 and 1.0047 — the right verdict for a partly wrong reason. Fixing the
grouping moved both ratios three times closer to unity, which is the outcome a
real single closure predicts and a coincidence would not.)

One limit stated honestly: this establishes one closure per *motion cycle*. A cam carrying
two identical lobes would turn the shaft twice per cycle and nothing observable could
distinguish that. It would also change no behaviour, because every pose and gesture in
§3/§6 is defined against the motion cycle.

### What the switch actually does — and why it looks like several closures

Per revolution the switch makes **one contact with a long dwell**, bounded by microsecond
bounce at both edges. Forward, from the raw ring:

```
0.000000  CLOSED   entry, 3 further transitions inside 358 µs
0.082972  open     ← 82.6 ms dwell
7.927263  CLOSED
8.006733  open     ← 79.5 ms dwell
```

Dwell is **72–75 ms forward** and **101–109 ms backward** — the backward dwell is longer
because the cam is slower there, not because the feature is wider.

The exit bounce reads as a *second* closure. `closures()` therefore counted **12 closures
for 7 real crossings** forward and **8 for 6** backward. It is also intermittent: one
forward revolution registered no exit bounce at all, so the miscount is not even a constant
offset.

⚠ **This was a live defect in host analysis — since fixed.** `nigel_api/tracelog.py`
defaulted `coalesce_us` to 5 ms, below the dwell, so every closure split in two. §8 already
recorded this exact pitfall and prescribed **500 ms**: above the widest closure (109 ms) and
far below the shortest revolution (2.46 s at PWM 255). The constant was re-chosen wrong in
new code five days after the pitfall was written down, because "match the firmware's debounce
default" is a plausible-sounding justification for the wrong quantity. Now `COALESCE_US`,
with the reasoning attached to the constant rather than to a document nobody re-reads.

Re-derived from the same raw traces after the fix, both takes match ground truth exactly:

| | closures before | closures after | real crossings | rhythm before | rhythm after |
|---|---|---|---|---|---|
| forward | 12 | **7** | 7 | irregular | **uniform** |
| backward | 8 | **6** | 6 | irregular | **uniform** |

✅ **The firmware was never affected, and `limit:home` is sound.** An earlier draft of this
section claimed homing could latch on the break-edge bounce and park ~1% of a revolution
late. That was wrong. `limitTask()` calls `onIndex()` only on the *debounced falling* edge;
a break-edge bounce is a rising edge and cannot register as an index, and the 5 ms firmware
debounce comfortably outlasts the 358 µs make bounce. Checked on the bench rather than
argued: a 48.786 s six-revolution run advanced `indexCount` by **exactly 6** (712 → 718).

The lesson worth keeping is about the two debounce quantities that share a name. The
firmware's decides when a *level* has held long enough to be believed, from live samples.
The host's has to bridge an entire *contact* in a post-hoc edge list. Reusing the firmware's
number for the host's job is the mistake, and it looked like consistency.

### ⚠ `BACKWARD_SLOWDOWN` is PWM-dependent, and wrong at PWM 100

`bodycam.py` carries a single constant, 1.014, fitted on the only three backward points that
survived §1 — all of them PWM 150–210, where the ratio genuinely is 1.010–1.019.

Measured at PWM 100 on 2026-08-01: **backward / forward = 1.1153.** Eleven percent, not one
and a half.

| | table / derived | measured 2026-08-01 | error |
|---|---|---|---|
| forward, PWM 100 | 8.131 s | 7.6813 s | table 5.5% slow |
| backward, PWM 100 | 8.245 s (forward × 1.014) | 8.5666 s | derived 3.8% fast |

This is not warm-up drift. The backward take was shot three minutes *after* the forward one,
and §6c establishes that warm-up makes the mechanism faster — so the true gap is if anything
wider than measured. Physically it is unsurprising: at low duty, direction-dependent friction
and gravity matter far more relative to torque than they do at PWM 210.

**Why it bites:** `plan_gesture` repeats a stroke by driving forward, then backward the same
span. With the backward period ~10% wrong the return leg misses, and because each repeat
starts where the last one ended, **the error accumulates across strokes** — the third flap is
displaced far more than the first. That is the reported symptom almost exactly.

Do not patch this by editing the constant. The backward table has no measured point below
PWM 150; it needs one at 100 and one at 120 before any fit is honest.

### Session drift, again

Forward at PWM 100 measured 7.878 s cold (13:06) and 7.681 s warm (13:22) — 2.5% within one
session, consistent with §6c's warm-up finding and a further reason the scale ratio there is
load-bearing rather than decorative.

Raw takes preserved at `docs/electronics/takes/2026-08-01-{fwd,bwd}.json`, each carrying the
verbatim `trace_reply` so any of this can be re-derived without the bird.

---

## 7. Note on the production bird's "dead" body motor

A hypothesis was raised that the production bird's body motor, recorded in the backlog as dead
("no response at any PWM"), might simply have **reversed leads** — so every `forward` command
drives that cam backward.

**Initially this looked strong and it is now much weaker.** It rested on backward producing no
visible movement, and §5 shows backward moves the bird at ~25% of forward's amplitude. Reversed
leads would therefore present as a *weak* bird, not a dead one, and the backlog specifically
records absence rather than weakness.

Still worth the ten-second test, because it is cheap and diagnostic either way:

```bash
printf 'motor1:backward:180\n' | nc esp-1.local 5000
```

A full smooth wing lift on `backward` would indicate reversed leads. A twitch, or nothing, would
not. **Do not cancel the skin-transplant plan on the strength of this hypothesis** — it was
oversold once already.

---

## 8. Analysis pitfalls — both of these produced confidently wrong numbers

Recorded because each cost real time and would recur.

**Closure grouping threshold.** A closure emits edges at its start *and* again 40–100 ms later at
its end, plus microsecond bounce at each. Grouping edges at a 10 ms threshold splits every
closure into two events; a median filter then keeps those ~96 ms intra-closure gaps and discards
the real multi-second inter-closure gaps as outliers. The result was a "period" of 0.079 s
instead of 6.146 s — off by 78×, and internally consistent enough to look plausible. Group at
500 ms: above the widest closure, far below the shortest revolution.

> **It recurred on 2026-08-01, five days after this paragraph was written.** New code
> (`nigel_api/tracelog.py`) chose 5 ms — matching the *firmware's* debounce default, which is a
> plausible-sounding reason and the wrong one. Firmware debounce suppresses bounce within an
> edge; this threshold has to span an entire 40–110 ms contact. Writing the pitfall down was
> not enough to prevent it, because the new code had a locally sensible justification for the
> same mistake. See §6d.

**Colour thresholds fitted by eye.** The wings look teal but read only 3–5 levels greener than
blue in an underexposed frame; a threshold of `g > b + 10` found nothing at all. Loosened, the
wing and body masks then started trading the *same* pixels as illumination shifted, producing a
signal that measured exposure rather than anatomy. Sample actual pixel values before trusting any
colour rule, and prefer geometric measures (silhouette extent, topmost pixel) which need no
calibration.

**Lighting dominates all of it.** The first take was backlit by window blinds — the bird
underexposed and the cream blinds contaminated every warm-colour mask. A front-lit take against
a plain dark backdrop made the same measurements trivial. Fix the light before writing analysis
code.

---

## Eye switch (GPIO 32) — blink and squint

Wired 2026-07-27. The eyes are driven by **motor 2 in reverse**, the same
direction that articulates the head. One direction both opens and closes the
lids: there is no separate open and close drive. A cam-driven switch closes
once per complete lid cycle, so the switch marks *cycle completion*, not lid
position.

### The switch is invisible to a debouncer

The contact rests **open** and closes for **under 3 ms**. The body switch's
5 ms debounce — a sensible number there — makes this switch's closure
completely undetectable. The first implementation was a two-phase state
machine waiting on the debounced level, and it could never fire even once.
It was not mistuned; it was structurally incapable of triggering.

Pulses are therefore counted **in the ISR**, where debounce cannot hide them.
Edges more than `EYE_PULSE_GAP_US` (20 ms) apart start a new pulse; anything
closer is contact bounce inside the same one. The debounced level is still
maintained for `eye:status`, but nothing depends on it.

### `eye:blink:<n>` is exact only at PWM ≤ 180

Asking for 2 blinks, 8 trials per step:

| PWM | result | exact |
|-----|--------|-------|
| 120 | 2,2,2,2,2,2,2,2 | 8/8 |
| 160 | 2,2,2,2,2,2,2,2 | 8/8 |
| 170 | 2,2,2,2,2,2,2,2 | 8/8 |
| 180 | 2,2,2,2,2,2,2,2 | 8/8 |
| 190 | 2,3,2,3,2,3,2,3 | 4/8 |
| 200 | 3,3,2,2,3,2,3,2 | 4/8 |
| 255 | 2,3,2,3,2,3 | 3/6 |

The error is always **one over, never one short**, and the boundary is sharp —
perfect through 180, half-wrong from 190 up. `eye:blink` now **rejects**
PWM > 180 rather than silently miscounting.

**Two plausible fixes were tried and neither worked.** Both are recorded
because each one *sounds* right and would otherwise be tried again:

1. **Stop from the ISR instead of the main loop.** The theory was loop latency:
   at high PWM the next pulse arrives before `eyeTask()` runs again. Moving the
   motor cut into the ISR changed nothing. Loop latency is not the cause.
2. **Short brake instead of coast.** The theory was mechanical momentum: the
   ISR fires on time but the cam freewheels through the next contact. Driving
   both inputs HIGH to actively resist changed nothing either (190 stayed 4/8).
   Momentum is not the cause. This was reverted.

The remaining suspect is the **pulse grouping** itself: above ~180 a single
contact may fragment into two groups more than 20 ms apart and get counted
twice. That would explain why the error is always *one extra* and never one
missing. **Untested** — it stays a hypothesis, not a fix.

### `eye:squint` — partial, and position-dependent

Discovered by accident: several single blinks returned in 45–59 ms, far short
of a cycle, because the cam happened to be sitting near the contact. A short
timed run reads as a squint rather than a blink.

A squint cannot be expressed as a pulse count — the switch only fires at the
*end* of a cycle, so a partial movement has no edge to stop on. It is defined
by duration instead. But whether a given duration stays partial depends on
where the cam already is, which is not knowable. Measured, 4 trials each:

| duration | pulses | partial? |
|----------|--------|----------|
| 25 ms | 0,0,0,0 | always |
| 40 ms | 1,0,0,0 | sometimes |
| 55 ms | 0,1,1,0 | sometimes |
| 70 ms | 1,1,1,1 | never |

**Syncing to a pulse first makes this worse, not better.** A blink ends with
the cam sitting *on* the contact — the closest possible starting point, not
the furthest. That was tried on exactly that backwards reasoning and produced
`squint 70 -> 1 pulse` and `squint 110 -> 1 pulse`.

Since duration alone cannot guarantee a partial movement, `eye:squint` is
bounded by **time or contact, whichever comes first**, and reports which:

- `result=squint` — the clock expired first; lids are partly closed.
- `result=rest` — a contact arrived first; lids completed the cycle and are
  back at rest.

It can no longer run *through* a contact and stop at an arbitrary point in the
following cycle. The caller always ends in one of two known positions and is
told which. Durations ≤ 25 ms are partial every time; longer ones are a coin
flip that now resolves honestly instead of silently.

The cam holds position unpowered, so a squint persists until something else
moves the lids. `eye:blink:1` completes the cycle back to rest.

### Not yet in the API

`eye:blink` / `eye:squint` are firmware primitives only. The `blink` in the
idle daemon is the older *timed* head-motor blink and is unrelated — it does
not use this switch.
