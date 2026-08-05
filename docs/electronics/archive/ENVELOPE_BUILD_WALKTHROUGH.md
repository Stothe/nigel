# Nigel Envelope Circuit — Total Beginner Build Walkthrough

A hold-your-hand guide to building the corrected envelope follower from
[NIGEL_ENVELOPE_REVIEW.md](NIGEL_ENVELOPE_REVIEW.md). No electronics knowledge
assumed. Every part placement is a breadboard row number, and every stage ends
with a multimeter check so you know it worked before moving on.

**Board plan (final, late Jul 2026):** the envelope lives on the **main
breadboard assembly**, on the mostly-empty right-hand board, using rows 25+
(the free space past the ESP32's pins). Power is **3.3 V only**, from the
middle power bus. This replaced the earlier daughter-board idea — same
circuit, same checkpoints, new addresses.

**Orientation for every instruction below** (matches the board's printed
numbers): the ESP32 is at the low-numbered end (its pins own rows ~1–22 of
this board); **row numbers increase going toward the lonely binary USB power
module**. "Left" = toward the **middle power bus** (the rail pair between the
two boards); "right" = toward the board's outer rail pair. The circuit runs
**from the far end back toward the ESP**: audio comes in around row 48, and
the finished envelope exits at row 27, right next to the ESP32.

Companion docs: [GRAB_BAG_IDENTIFICATION_GUIDE.md](GRAB_BAG_IDENTIFICATION_GUIDE.md)
for identifying parts, and the visual diagram (envelope-breadboard-diagram.html).

---

## ⏸ RESUME HERE — build paused mid-Stage 5 (Jul 2026)

**Verified working, do not rebuild:**

| Stage | Status | Evidence |
|---|---|---|
| 1 — Power | ✅ PASS | middle bus + right rails both 3.3 V, both blue stripes grounded |
| 2 — Audio in | ✅ PASS | tone confirmed at row 48 |
| 3 — Node A | ✅ PASS | row 44/45 reads 0.00 V DC |
| 4 — Rectifier | ✅ PASS | node B (row 32) = **0.90 V steady** on 1 kHz tone, drains on silence |
| 5 — Gain of 2 | ❌ FAIL | pin 7 (row 37 right) reads **0.92 V** — unity gain, should be ~1.8 V |
| 6, 7, 8 | not started | |

**Your calibration number: T ≈ 0.64 V** (node B 0.90 ÷ 1.4).
⚠️ **PC volume is locked at the setting used for that measurement — do not
change it.** All thresholds scale from it.

**Where to pick up — Stage 5 diagnosis.** Pin 7 equal to node B means unity
gain: the op-amp is buffering, not amplifying. Ground was already confirmed
good on both rails, so two suspects remain:

- **Rg open** — the 10 kΩ from pin 6 to ground isn't connecting. No current
  through the feedback resistor → no voltage drop → pin 6 follows pin 7.
- **Rf shorted** — pin 6 and pin 7 tied directly instead of through 10 kΩ.

Voltage can't distinguish them (pin 6 reads 0.9 either way). **Power off,
meter on 20k:**

1. **Row 38 right ↔ right blue stripe** → expect ~`10`. **OL = Rg open, that's the fault.**
2. **Row 38 right ↔ row 37 right** → expect ~`10`. **Near `0` = Rf shorted.**

In-circuit readings near the chip run low; 8–10 is fine. Only OL or near-zero
convicts. Also check placement by eye — right-side rows are **36 = pin 8,
37 = pin 7, 38 = pin 6, 39 = pin 5**. Landing the ground resistor on row 37
instead of 38 produces exactly this unity-gain symptom.

**Firmware is already done and flashed** (esp-2.local): 100 Hz ADC on GPIO32,
`env` / `env:stream:on` / `beak:on` / `beak:threshold:N` etc. Beak sync is OFF
by default — leave it off until the envelope board actually works, since a
floating GPIO32 reads ~2400 counts of noise.

### Hard-won debugging lessons from the first attempt

- **Power must be ON for voltage tests.** An entire diagnostic round was run
  unpowered; audio still propagates through the passive parts, so pin 1 and
  row 34 appeared to "dance" while the op-amp was doing nothing. Confirm the
  module is live before trusting any voltage reading.
- **The meter's lowest AC range is 200 V** — it reads line-level audio as 0.
  Use the 30 Hz dance test on the lowest DC range instead.
- **In-circuit resistance readings are unreliable** anywhere near the chip.
  Sneak paths through the op-amp's inputs and the clamp diode make readings
  vary by range (row 45 read 60.7 k on 200 k but 10 on 20 k). Only free-air
  measurements are trustworthy; in-circuit, treat only OL vs near-zero as
  meaningful.
- **~2.0 V solid at any op-amp output = railed** on a 3.3 V supply. That's the
  signature of a floating input, not a working signal.
- **The "amputation test"**: pull one leg of a suspect part and see if a node's
  voltage collapses. Isolates which component is feeding a node.

---

## What you're building, in plain English

Audio is a wiggly voltage that swings above and below zero really fast —
too fast for the ESP32 to make sense of directly. This circuit turns the
wiggle into a slow-moving DC level that just says "how loud is it right now":

1. **A capacitor** blocks any DC junk from the PC, letting only the wiggle through.
2. **An op-amp + diode** (the "precision rectifier") keeps only the upward
   wiggles and uses them to fill up a storage capacitor — like rain filling a
   bucket. The op-amp's job is to cancel the diode's 0.6 V "toll," so even
   quiet audio gets through.
3. **A bleed resistor** puts a small hole in the bucket, so the level falls
   back to zero about 200 ms after the sound stops.
4. **A second op-amp stage** doubles the level so the ESP32 gets a nice big
   signal.
5. **A small output network** (one resistor + one capacitor) hands the signal
   to the ESP32's ADC cleanly.

The ESP32 then reads "bucket level" 100 times a second: high = talking, open
the beak; low = silence, close it.

## Running on 3.3 V (why there are only 2 diodes)

The LM358 works fine from 3.3 V (rated down to 3 V). Its output can't go
above roughly **1.8 V**, so the doubled envelope flattens there on very loud
audio — harmless for "is someone talking" detection, and it means the circuit
**physically cannot exceed the ESP32's 3.3 V limit**. That's why the 5 V
design's two output clamp diodes are deleted: only 2 diodes in this build
(the input clamp stays — audio swings negative no matter the supply).

*Future upgrade path (not needed now):* if the envelope ever needs real
dynamic range (proportional beak drive), move pin 8 to 5 V and put the two
1N4148 clamps back at node C. For thresholding, 3.3 V is the better design.

## Can I break anything? (mostly no)

Everything here runs at 3.3 V. The casualties list: the **LM358** if power is
reversed (kit has 4), the **10 µF cap** if installed backwards, and the ESP32
pin is essentially safe by physics on this design.

Golden rule: **change wiring with power unplugged, then power up, then measure.**

⚠️ One main-board-specific rule: the TB6612 and motor wiring live near the
ESP end. Keep the audio-side wiring (jack, amp) at the far end where it's
mapped, and don't route audio jumpers alongside motor wires.

## Multimeter crash course (the only two settings you need)

- **DC volts** (V⎓) — almost every check. Black probe in COM, held on a
  ground point; red probe touches the test point.
- **AC volts** (V~) — only for measuring the audio wiggle itself. ⚠️ Steve's
  meter's lowest AC range is 200 V, which reads line-level audio as 0. Use
  the **slow-tone dance test** instead: set the tone generator to **30 Hz**,
  meter on the lowest DC range — the display dances around zero when audio
  is present, sits at solid 0.00 when it isn't. And get **T** from the
  circuit once stage 4 works: with a 1 kHz tone, **T ≈ node B ÷ 1.4**.
- Bonus: **Ω** — measure every resistor before placing it instead of reading
  color bands (10 kΩ ≈ 9.5–10.5 k; 1 kΩ ≈ 0.95–1.05 k). Power off, part out
  of circuit.
- Continuity/beep — used once, to identify the jack breakout's pins.

Probing tip: poke a short spare jumper wire into the row you want to measure
and touch the probe to that.

## Rails for this build — label with tape

| Rail | Carries | Comes from |
|---|---|---|
| MIDDLE bus, red stripe | **3.3 V** | wire from the lonely binary's 3V3 output |
| MIDDLE bus, blue stripe | ground (GND) | lonely binary GND |
| RIGHT (outer) pair | copies of the same | two bridge jumpers at the high-row end |

Wire 3.3 V to the **red** stripe and GND to **blue**, then confirm with the
meter before anything else. The ESP32's ground is already common through the
board. **No 5 V touches this circuit** — 5 V exists elsewhere on the assembly
(motor supply, amp), which is exactly why the tape labels matter.

## Know your parts (5 minutes, saves an hour)

- **Resistors** — direction doesn't matter. Measure with the meter, tape-flag
  the value. Per bird: 5× 10 kΩ, 2× 1 kΩ, 1× 100 kΩ (variety pack).
  ⚠️ **Variety-pack trap: "10R" is NOT a misprint of "10K."** R = plain ohms,
  K = thousands — a 10R is 10 Ω, a thousand times too small, and its color
  bands nearly match 10K's (only the third band differs). On the meter a 10K
  reads ~10 **with a "k"** on the display; a 10R reads ~10 with no k. Same
  trap exists for 1R vs 1K and 100R vs 100K. When in doubt: measure.
- **1N4148 diodes** ×2 — glass beads, **black band = cathode ("exit")**.
  Direction MATTERS.
- **10 µF electrolytic** — **can stripe marks the − leg** (also shorter leg).
- **100 nF ceramics** ×2 — discs marked "**104**", no direction.
- **LM358** — 8-leg chip; **notch/dot end marks the pin-1 end**.

## The map (where everything lives — right-hand board)

| Row | Side | Name | What it is |
|---|---|---|---|
| ~1–22 | left cols | ESP32 | already there — don't touch |
| 27 | right | **node C** | protected output → short wire to GPIO32 |
| 30 | left | — | bleed resistor midpoint |
| 31 | left | — | 10 µF minus leg (the row *beyond* node B, toward the ESP) |
| 32 | left | **node B** | the envelope ("bucket level") — the star test point |
| 34 | left | — | rectifier diode → 1 kΩ junction |
| 36–39 | straddling | LM358 | **notch toward row 36 — toward the ESP end** |
| 45 | left | **node A** | audio after the DC-block cap |
| 48 | left | audio in | tip jumper from the jack breakout |
| ~51–57 | left | jack | breakout board plugs in here (exact rows flexible) |

Chip pin map, notch toward row 36 (⚠️ this flips again from the daughter-board
plan — trust this table, not memory):

| Chip row | Left hole | Right hole |
|---|---|---|
| 36 (notch end) | pin 1 | pin 8 |
| 37 | pin 2 | pin 7 |
| 38 | pin 3 | pin 6 |
| 39 | pin 4 | pin 5 |

---

# The build — 7 stages, meter check after each

## Stage 1 — Power the middle bus

**Wiring:**
1. Wire: lonely binary **3V3** output → middle bus **red** stripe.
2. Wire: lonely binary **GND** → middle bus **blue** stripe.
3. Bridge jumper at the high-row end: middle blue → right-pair blue.
4. Bridge jumper at the high-row end: middle red → right-pair red.

**✅ Meter check (black probe on the middle blue stripe for this and every
check):**
- Middle red stripe: **3.2–3.4 V**.
- Right-pair red stripe: **3.2–3.4 V** (proves the bridge).
- If you see ~5 V instead: the lonely binary's side-switch is on 5V — flip it
  to 3V3 before going further. If 0 V: wrong stripe or module unpowered.

## Stage 2 — Audio jack + source check

The jack is a breadboard-pluggable breakout — no soldering (unless its header
pins shipped loose in the bag; most come attached).

**Wiring:**
1. Plug the breakout into the far free rows so its pins land around
   **rows 51–57, left columns** (exact rows don't matter — note which ones).
2. **Identify the pins — don't trust printed labels; pin order varies.**
   Aux cable into the breakout, other end free, meter on continuity (beep).
   Probe the free plug's **very end (tip)** and hunt along the breakout's
   rows for the beep → that's your tip row. Repeat on the **long barrel
   (sleeve)** → ground row. (Rings unused; on TRRS breakouts sleeve may beep
   on two pins — either works.)
3. Jumper: tip's row → **row 48 left**.
4. Jumper: sleeve's row → middle blue stripe (GND).
5. PC → cable → breakout. Tone generator (szynalski.com/tone-generator),
   1 kHz, PC volume ~70 %.

**✅ Meter check (AC volts ~):** probe row 48 with tone playing:
**roughly 0.2–0.7 V AC.** Write it down — call it **T**. If ~0: volume muted,
wrong output device, or the tip jumper is on a ring pin's row.

## Stage 3 — Input network (node A)

**Wiring (power unplugged):**
1. 100 nF ("104"): one leg row 48, other leg row 45.
2. 100 kΩ: one leg row 45, other stretched to the middle blue stripe.
3. 1N4148: **band end in row 45**, plain end to the middle blue stripe.
   ⚠️ Band to row 45, NOT to ground.
4. 10 kΩ: one leg row 45, other leg row **38 left** (will meet pin 3).

**✅ Meter check:** power up, tone on. Row 45 **DC**: ≈ **0 V** (±0.05).
Row 45 **AC**: ≈ **T**. DC far from 0 → the 100 kΩ isn't seated.

## Stage 4 — The precision rectifier (the heart)

**Wiring (power unplugged):**
1. Seat the LM358 across the ravine on rows 36–39, **notch toward row 36 —
   toward the ESP32**. Press firmly, no folded legs.
2. Jumper: row 36 **right** (pin 8) → right-pair red stripe (3.3 V).
3. Jumper: row 39 **left** (pin 4) → middle blue stripe (GND).
4. 1N4148: plain end (anode) in row 36 **left** (pin 1), **band end in
   row 34 left**.
5. 1 kΩ: one leg row 34, other leg row 32 (node B).
6. Jumper: row 37 **left** (pin 2) → row 32. ⚠️ **THE fix.** Feedback comes
   from node B, after the diode — never from pin 1.
7. 10 µF: **+ leg row 32, − (stripe) leg row 31** — the stripe leg goes in
   the row *toward the ESP*. Jumper row 31 → middle blue stripe.
8. Bleed: 10 kΩ row 32 → row 30, second 10 kΩ row 30 → middle blue stripe.

**✅ Meter check (DC on row 32 = node B):**
- PC silent: **under 0.02 V.**
- 1 kHz tone: **steady ≈ 1.4 × T** (e.g. T = 0.5 → ~0.7 V).
- Stop the tone: drains to ~0 in about a quarter second.
- Music: bounces with the beat. That IS the envelope.

**If it's wrong:**
- ~0.1 V with tone → the pin-2 jumper is on pin 1's row (36) or missing —
  the classic bug.
- Always 0 → diode backwards (band toward row 34), chip unpowered (pin 8 =
  3.3 V, pin 4 = 0 V), or chip rotated 180°.
- Climbs by itself in silence → 100 kΩ at node A missing.

## Stage 5 — The gain-of-2 stage

**Wiring (power unplugged):**
1. Jumper: row 32 left (node B) → row 39 **right** (pin 5).
2. 10 kΩ: one leg row 38 **right** (pin 6), other stretched to the
   right-pair blue stripe (GND).
3. 10 kΩ: one leg row 38 **right** (pin 6), other leg row 37 **right** (pin 7).

**✅ Meter check (DC, row 37 right = pin 7):** with tone: **≈ 2 × node B**;
flattens at ≈ **1.8 V** on loud audio (LM358 ceiling on 3.3 V — expected).
Silence: under 0.05 V. Pin 7 = node B exactly → pin-6 resistors not connected.

## Stage 6 — Output network + node C

**Wiring (power unplugged):**
1. 1 kΩ: one leg row 37 **right** (pin 7), other leg row 27 **right** (node C).
2. 100 nF ("104"): one leg row 27, other to the right-pair blue stripe.

**✅ Meter check (DC, row 27):** same as pin 7 (within ~0.05 V). Crank the
volume: tops out ~**1.8 V** — far below the ESP32's limit, by physics.

## Stage 7 — Connect the ESP32 and watch it work

**Wiring:** one short jumper: row 27 right → the ESP32's **GPIO32** pin row.
(That's the payoff of putting node C at row 27 — the ADC wire is a couple of
inches, not a drape across the board.)

Test sketch (testing only — beak logic comes later):

```cpp
const int ENV_PIN = 32;
void setup() {
  Serial.begin(115200);
  analogSetPinAttenuation(ENV_PIN, ADC_11db);  // full-range readings
}
void loop() {
  Serial.println(analogRead(ENV_PIN));
  delay(10);  // 100 Hz
}
```

Serial Plotter: silence flatlines **under ~100**; speech/music bursts
**500–2200**. Talking shows gaps between words — your beak rhythm. Then wire
the threshold logic per the backlog (threshold ~300, ~100 ms hold-open in
firmware before blaming hardware for chatter).

## Optional stage 8 — Nigel's speaker off the same jack

Same audio feed drives Nigel's voice: the envelope tap draws essentially
nothing, so an amp sits in parallel.

1. **PAM8403 with volume knob** (from the 5-pack). NOT MAX98357 (I2S-only).
2. Amp **IN+** ← wire from **row 48** (spare holes in the audio-in row).
   Amp GND → ground.
3. Amp power: **5 V + GND** — from the lonely binary's 5 V side, at the far
   end of the board, away from the envelope rows.
4. Speaker → amp output. Keep amp/speaker wires clear of the input rows.

**Volume coupling gotcha:** PC volume now scales BOTH loudness and envelope.
**Set PC volume once** (the ~70 % you calibrated T at), then only ever adjust
loudness on the amp's knob.

**✅ Check:** music plays and node B (row 32) bounces exactly as before. If
readings shrank when the amp connected, add a 10 kΩ in series with the amp's
IN+ wire.

---

## General debugging, when a stage check fails

1. Power off. Reseat every part in that stage — half-seated legs are cause #1.
2. Check the three directional parts: diode bands (rows 45 and 34), 10 µF
   stripe (row 31 — toward the ESP!), chip notch (row 36 — toward the ESP!).
3. Meter on Ω, power off: probe between points that should connect (pin 2's
   row 37 to node B's row 32) — ~0 Ω finds broken jumpers fast.
4. Chip power at the pins: row 36 right ≈ 3.3 V, row 39 left = 0 V.
5. Still stuck: fresh LM358 (you have spares).
6. Dancing readings when you touch things → a ground is missing; recheck
   stage 1.
7. Envelope floor rises when motors run → audio wiring drifted too close to
   the TB6612 side; re-route and raise the firmware threshold.

## Complete parts checklist

Per bird — two identical builds planned (this one first, then Nigel's board).
From stock: LM358 (kit ×4), 104s (big bag), all resistors (variety pack).
From the bulk order: 1N4148s, 10 µF (cap variety pack — kit also had 2),
jack breakouts, PAM8403 amps.

- [ ] LM358 ×1
- [ ] 1N4148 ×2
- [ ] 100 nF "104" ×2
- [ ] 10 µF electrolytic ×1
- [ ] 10 kΩ ×5 · 1 kΩ ×2 · 100 kΩ ×1
- [ ] 3.5 mm jack breakout ×1 (identify pins by beep test, stage 2)
- [ ] aux cable, jumper wires
- [ ] stage 8: PAM8403 (knob version) ×1, spare 10 kΩ
