# Nigel Envelope Follower — Second Opinion Review

Review of the ESP32 ADC audio envelope design in
`/Users/steve/nigel-ask-bird/docs/NIGEL_BACKLOG.md` (lines 55–69), per the brief
`~/Desktop/nigel-envelope-second-opinion.md`. Reviewed 2026-07-22.

> **Addendum (late Jul 2026):** the build moved to a small 3.3 V-only daughter
> breadboard. This review's analysis assumed a 5 V supply; at 3.3 V the LM358
> ceiling drops to ~1.8 V (harmless for thresholding, envelope just compresses
> on loud audio) and the two output clamp diodes become unnecessary — the ADC
> can no longer be overdriven by physics. Current build docs:
> ENVELOPE_BUILD_WALKTHROUGH.md + envelope-breadboard-diagram.html.

**Overall verdict: the architecture is right, the schematic as drawn has three
wiring errors — two of which together would make the circuit output nearly
nothing.** The topology choice (precision rectifier → smoothing cap → buffer →
protected ADC) is sound and well matched to the ESP32-thresholds-in-firmware
plan. The errors are all fixable with parts already in the NightFire kit.

---

## The three bugs

### Bug 1 (critical): the rectifier is NOT a precision rectifier as drawn

As drawn: pin 2 (−) is tied to pin 1 (output), and the 1N4148 sits between
pin 1 and the smoothing cap. That is a **unity-gain buffer followed by a
passive diode** — the full ~0.6 V forward drop lands on the envelope, which is
exactly the failure the op-amp was supposed to eliminate. Quiet audio
(< 0.6 V peak) produces zero output.

A true superdiode closes the feedback loop **around** the diode:

- pin 1 → diode → node B (top of smoothing cap)
- pin 2 (−) → **node B**, not pin 1

Now when the input exceeds the cap voltage, the loop drives the cap until
node B equals the input peak — the diode drop is inside the loop and cancels.
When the input falls below the cap voltage, the diode blocks and the cap
holds. This is the standard peak-detector/envelope topology (ESP AN-001
Fig. 1; Wikipedia "Precision rectifier"; Horowitz & Hill, active rectifier
section).

**Fix: move the pin 2 wire from pin 1 to node B.** One jumper.

### Bug 2 (critical): input clamp diode is backwards

"1N4148 cathode to GND" at node A means anode at node A → the diode conducts
when node A rises above +0.6 V. That **clamps the positive (signal) half** at
0.6 V and leaves negative swings unclamped — inverted from the intent. Combined
with Bug 1 (0.6 V diode drop), max envelope ≈ 0.6 − 0.6 = ~0 V. This pair of
bugs is likely why different tools gave contradictory predictions about the
circuit's behavior.

**Fix: flip it — anode to GND, cathode to node A.** Clamps negative swings at
−0.6 V, passes positive swings untouched.

### Bug 3 (moderate): no DC return path at node A

Node A connects only to a cap, a diode, and the op-amp input. The LM358's PNP
input stage pushes ~45 nA of bias current *out* of the pin with nowhere to go;
node A drifts until a diode conducts, and the input operating point is
undefined. Every AC-coupled op-amp input needs a DC return resistor.

**Fix: 100 kΩ from node A to GND.** Sets the input at 0 V DC and gives a
15.9 Hz input high-pass corner (fine for speech). Also add **10 kΩ in series
between node A and pin 3** — with the −0.6 V clamp, the input can sit ~0.3 V
below the LM358's −0.3 V absolute-max input rating, and the series resistor
limits the fault current to harmless microamps (the original BAT54S at −0.3 V
was the cleaner choice; 1N4148 + series R is an acceptable substitute).

---

## Answers to the 8 questions

**1. Is the rectifier topology correct as drawn?** **No** — see Bug 1. The
diode must be inside the feedback loop (feedback taken from node B, after the
diode). As drawn it's a buffered passive rectifier with the full diode drop.
Your suspicion in the brief was exactly right.

**2. Should the input be biased to Vcc/2?** **No.** Vcc/2 biasing is for
stages that must amplify both halves of the waveform. A half-wave positive
peak detector wants a ground-referenced input, and the LM358 is one of the few
common op-amps this works with: its input common-mode range *includes* ground,
and its output pulls to within millivolts of ground with a resistive load to
GND (which the bleed resistor provides). On the negative half-cycle the op-amp
output simply sits at ground and the diode blocks — the cap holds the envelope.
Biasing at 2.5 V would ride the envelope on a 2.5 V pedestal, wasting most of
the ADC range and complicating thresholding. Reference: single-supply
rectifier designs in TI SBOA296 bias only when the amp can't reach ground —
the LM358 can. ESP AN-001 discusses single-supply operation of these circuits.

**3. Is 10 µF + 100 kΩ (~1 s) the right time constant?** **Too slow.**
Published envelope followers for speech/VU use ~1–10 ms attack and
~100–300 ms release. At 1 s the beak will hang open between words and smear
syllables together (your own backlog note anticipated this — "reduce to 47 kΩ").
Recommend **20 kΩ bleed (two kit 10 kΩ in series) → τ ≈ 200 ms**, and put
**1 kΩ in series between the rectifier diode and node B** → 10 ms attack.
The 1 kΩ also stops the LM358 from driving the 10 µF cap dead-short through
the diode (stability + current limit). Final syllable-level gating belongs in
firmware anyway (hysteresis + hold time), so err on the fast side in analog.

**4. Is 10 kΩ + 1N4148 clamp adequate ADC protection?** **Yes, with a
caveat.** 1N4148 reverse leakage is ~25 nA — through the series resistor
that's microvolts of error, a non-issue. The real protection math: an LM358 on
5 V can only swing to ~Vcc − 1.5 = 3.5 V, and ESP32 absolute max is 3.6 V, so
the op-amp's own swing limit is the primary protection; the clamps only catch
faults (miswiring, static). Note the 3.3 V-side 1N4148 clamps at ~3.9 V —
above ESP32 abs max — so it's backstop-only; that's acceptable because the
driving source can't exceed 3.5 V. Use **1 kΩ** for the series element instead
of 10 kΩ: with the 100 nF at node C it keeps ADC source impedance low (the
ESP32 SAR ADC misreads from high-impedance sources). Orientation at node C as
specified in the brief is correct: anode-to-GND, cathode-to-3.3 V.

**5. Will the envelope swing 0–3.3 V?** **No — and it doesn't need to, but
add a little gain.** Line-level ±1 V peak → 1 V max envelope at unity, and
typical listening levels give 0.2–0.7 V. That's only ~900 ADC counts of range.
Since the second LM358 half is already in the signal path, make it a
**non-inverting gain-of-2** (two kit 10 kΩ: pin 6 → 10 kΩ → GND, pin 7 →
10 kΩ → pin 6) instead of a unity buffer. Envelope then spans ~0–2 V typical,
ceiling 3.5 V (op-amp rail limit) — comfortable margin, no extra parts beyond
two resistors. Unity would *work* for thresholding; gain-of-2 doubles your
noise margin for free. Drop the 10 kΩ between node B and pin 5 — a
non-inverting input is high-impedance and the resistor does nothing useful.

**6. Build order** — see test sequence below.

**7. Common failure modes** — see list below.

**8. What I'd change** — the fixes above, plus see "Alternative approach"
for the honest answer to "is there a better way."

---

## Corrected schematic

```
PC headphone tip ── 100nF ──┬── node A ── 10kΩ ── LM358 pin 3 (+)
PC sleeve ──────── GND      │
                            ├── 100kΩ ── GND          (DC return, Bug 3 fix)
                            └── 1N4148: ANODE─GND, CATHODE─node A   (Bug 2 fix)

LM358 half A (powered pin 8 = 5V, pin 4 = GND):
   pin 1 (out) ── 1N4148 (anode at pin 1) ── 1kΩ ── node B
   pin 2 (−) ─────────────────────────────────────── node B    (Bug 1 fix: feedback AFTER diode)

node B ──┬── 10µF (+) ── GND        (electrolytic + to node B)
         └── 20kΩ ── GND            (two 10kΩ in series; τ ≈ 200 ms)

node B ── LM358 pin 5 (+)
   pin 6 (−) ──┬── 10kΩ ── GND
               └── 10kΩ ── pin 7    (gain = 2)
   pin 7 (out) ── 1kΩ ── node C ── ESP32 GPIO32 (ADC1)

node C ──┬── 1N4148: anode─node C, cathode─3.3V   (over-voltage backstop)
         ├── 1N4148: anode─GND, cathode─node C     (negative backstop)
         └── 100nF ── GND                          (final smoothing + ADC reservoir)
```

## Revised BOM (vs. NightFire kit contents)

| Part | Qty needed | Kit has | Use |
|---|---|---|---|
| LM358P | 1 | 4 | Superdiode (A) + gain-of-2 (B) |
| 1N4148 | 4 | 5 | Input clamp, rectifier, 2× ADC clamp |
| 100 nF ceramic | 2 | 2 | DC block, node C |
| 10 µF electrolytic | 1 | 2 | Envelope cap |
| 10 kΩ | 5 | 5 | Input series ×1, bleed ×2, gain ×2 |
| 1 kΩ | 2 | 5 | Attack/stability R, ADC series R |
| 100 kΩ | 1 | not listed in kit | Node A DC return — **verify the kit's bonus parts include one**; a 47 kΩ–220 kΩ anything works (47 kΩ → 34 Hz corner, still fine) |
| 3.5 mm jack | 1 | ordered separately | Input |

Changes from original BOM: 100 kΩ moves from bleed duty to input DC return;
bleed becomes 20 kΩ (2×10 kΩ); buffer becomes gain-of-2 (+2×10 kΩ); 10 kΩ ADC
series resistor becomes 1 kΩ; +1 kΩ attack resistor; +1 1N4148 (4 total, kit
has 5).

## Test sequence (DMM only)

Common ground note: tie breadboard GND, ESP32 GND, and PC audio sleeve
together before trusting any reading. All voltages DC vs. GND unless noted.

1. **Rails.** Power the breadboard, nothing else wired to the LM358 yet.
   Pin 8 = 5.0 V, pin 4 = 0 V. Insert LM358 last, double-check orientation
   (dimple = pin 1 corner). A reversed or mis-seated LM358 dies silently —
   the kit's 3 spares exist for a reason.
2. **Source sanity.** Play a 1 kHz sine (any online tone generator) at ~70 %
   PC volume. DMM on AC volts across tip/sleeve: expect roughly 0.3–0.7 V AC.
   Note the value — it calibrates every later expectation.
3. **Input network.** Wire jack → 100 nF → node A network. DMM DC at node A:
   ~0 V silent, ~0 V with tone (it's AC-centered on 0; most DMMs read ~0 DC).
   AC at node A ≈ the value from step 2.
4. **Rectifier stage.** Wire half A, diode, 1 kΩ, 10 µF, 20 kΩ. Silence:
   node B < 20 mV. 1 kHz tone at 0.5 V RMS: **node B ≈ 0.65–0.7 V, steady**
   (DC ≈ input peak — a DMM reads smoothed DC fine here).
   *Diagnostic:* if node B reads ~0.05–0.15 V instead, the feedback is still
   on pin 1 — the diode drop is back (Bug 1 unfixed).
   Music: 0.1–0.8 V, bouncing with the beat. Pull the tone; node B should
   decay visibly over ~0.2–0.5 s on the DMM.
5. **Gain stage.** Wire half B. Pin 7 should track 2 × node B (tone:
   ~1.3–1.4 V; silence: < 40 mV).
6. **Clamp + node C.** Wire the 1 kΩ, clamps, 100 nF. Node C = pin 7 value
   (no load, so no drop across the 1 kΩ).
7. **ESP32.** GND first, then node C → GPIO32. `analogRead` at 100 Hz,
   `analogSetPinAttenuation(32, ADC_11db)`. Serial plot: silence < ~100
   counts, speech bursts 500–2500. Start threshold ~300/4095, add ~100 ms
   hold-open in firmware before calling it too peaky and touching the bleed R.

## Failure modes to watch on first power-up

- **Electrolytic reversed** — 10 µF + terminal must be at node B (the higher
  DC potential). Reversed, it leaks and may vent.
- **LM358 pinout/power** — pin 4 GND, pin 8 Vcc; no reverse protection.
- **Op-amp driving caps directly** — both big-cap loads are isolated by 1 kΩ
  resistors in the corrected design (attack R, ADC series R). If you see the
  envelope jitter wildly or the LM358 gets warm, check those resistors are
  actually in circuit; LM358s oscillate into direct capacitive loads.
- **Missing common ground** ESP32↔breadboard↔PC — symptoms: readings that
  change when you touch things, envelope floor way above zero.
- **Mains hum pickup** on long breadboard jumpers raises the silence floor;
  fix in firmware threshold, not hardware, unless it exceeds ~200 counts.
- **ESP32 ADC dead zone** below ~0.1 V — silence legitimately reads 0; don't
  set the threshold below ~100 counts and expect meaningful data there.
- **LM358 crossover distortion** — famous quirk, irrelevant here (the diode
  only uses one output polarity).

## Alternative approach (the "better way" question)

**Bias-and-sample: skip the analog envelope entirely.** Two 100 kΩ resistors
from 3.3 V to GND make a 1.65 V mid-rail bias; AC-couple the audio into it
through the 100 nF; run that node straight into GPIO32. The ±1 V audio rides
at 0.65–2.65 V, inside the ADC range. Firmware samples at 4–8 kHz (trivial for
a 240 MHz dual-core doing nothing else) and computes a rectified moving
average — attack, release, and hysteresis all become tunable numbers instead
of soldered parts. Three passive components, zero op-amp bugs.

Trade-offs: it moves complexity into firmware (which the brief explicitly
scoped out), envelope tuning requires reflashing instead of swapping a
resistor, and the raw ADC path is noisier — though thresholding doesn't care.
This is the approach I'd take starting from zero parts. **Given the kit is
already ordered and the corrected analog circuit is genuinely sound, building
the fixed LM358 version is a fine choice** — and node B is a lovely DMM-visible
debug point the firmware approach doesn't give you.

Not recommended: full-wave rectification (double the parts for negligible
envelope improvement on speech), dedicated envelope ICs (overkill), Vcc/2
biasing of the rectifier (see Q2).

## References

- [Elliott Sound Products AN-001, "Precision Rectifiers"](https://sound-au.com/appnotes/an001.htm) — Fig. 1 is the exact superdiode topology; discusses single-supply use and why the diode goes inside the loop. (Note: AN-001, not AN008.)
- [TI SBOA227B, "Half-Wave Rectifier Circuit" (Analog Engineer's Circuit Cookbook)](https://www.ti.com/lit/an/sboa227b/sboa227b.pdf) — precision half-wave design equations.
- [TI SBOA296, "Single-supply, high-input voltage, full-wave rectifier circuit"](https://www.ti.com/lit/pdf/sboa296) — single-supply biasing techniques and when they're needed.
- [Kenneth Kuhn, "Precision Diode Rectifiers"](https://www.kennethkuhn.com/students/ee431/precision_diode_rectifiers.pdf) — teaching notes on diode-in-loop vs. passive.
- [Wikipedia, "Precision rectifier"](https://en.wikipedia.org/wiki/Precision_rectifier) — quick topology reference.
- LM358 datasheet (TI SNOSBT3): input common-mode range includes V−; output swings to ~V− with resistive load to ground; abs-max input −0.3 V below V−.
