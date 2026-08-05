# Grab-Bag Component Identification Guide

**Project:** Nigel animatronic parrot — precision rectifier + envelope follower sub-board
**Tool required:** Cheap digital multimeter (DMM). Diode + continuity mode essential; capacitance mode a plus.
**Goal:** Sort the mixed grab-bag into labelled piles (by value) so we can finalize the BOM.

> **Workstation prep.** Spread a white sheet of paper on the table. Get ten
> small cups, mugs, or taped-together coin envelopes ("1Ω", "10Ω", "100Ω",
> "1k", "10k", "100k", "1M", "E-caps", "C-caps", "diodes/ICs"). Pre-print and
> tape the cheat sheets below to the table edge.

---

## 1. Resistors (through-hole, axial-lead)

### 1a. Color band table (4-band and 5-band)

Digits 0–9:

| Color  | Digit |
|--------|-------|
| Black  | 0     |
| Brown  | 1     |
| Red    | 2     |
| Orange | 3     |
| Yellow | 4     |
| Green  | 5     |
| Blue   | 6     |
| Violet | 7     |
| Grey   | 8     |
| White  | 9     |

Multiplier band (3rd band on 4-band; 4th band on 5-band):

| Color  | Multiplier |
|--------|------------|
| Black  | x1         |
| Brown  | x10        |
| Red    | x100       |
| Orange | x1k        |
| Yellow | x10k       |
| Green  | x100k      |
| Blue   | x1M        |
| Gold   | x0.1 (/10) |
| Silver | x0.01 (/100) |

Tolerance band (last band):

| Color  | Tolerance      | Notes                      |
|--------|----------------|----------------------------|
| Brown  | +/-1%          | 5-band resistors           |
| Red    | +/-2%          | 5-band                     |
| Gold   | +/-5%          | 4-band, very common        |
| Silver | +/-10%         | 4-band, older stock        |
| (none) | +/-20%         | Old carbon; ignore tolerance |

### 1b. How to orient and read

**4-band:** Hold the resistor so the **bands are on the LEFT** and there's a
wider gap before the right-most (tolerance) band. Then read left -> right:

- Band 1: 1st digit
- Band 2: 2nd digit
- Band 3: multiplier
- Band 4: tolerance

Example: Yellow Violet Red Gold = 4 7 x100 5% = **4.7 kOhm +/-5%**

**5-band:** Same orientation. Read:
- Band 1: 1st digit
- Band 2: 2nd digit
- Band 3: 3rd digit (extra precision digit)
- Band 4: multiplier
- Band 5: tolerance (usually brown = 1%, occasionally red = 2%)

Example: Brown Black Black Brown Brown = 1 0 0 x10 1% = **1.00 kOhm +/-1%**
(Brown-black-black-brown-brown is the giveaway "100" pattern for 1% resistors.)

Example: Red Violet Black Gold Brown = 2 7 0 x0.1 1% = 270 x 0.1 = **27 Ohm +/-1%**

### 1c. Printable E24 (1%) cheat sheet

The E24 series goes `... 1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1 ...` and repeats per decade.

For each value x decade, here are the color codes. The first two (3 for 5-band) are the digits; multiplier is the next; tolerance is the last (gold=5%, brown=1%).

**Common values, 4-band: `value, [b1 b2 mult] tol`** (read left to right; tolerance is gold or brown):

| Value | 4-band (gold 5%) | 5-band equivalent (digits from same colors) |
|-------|------------------|----------------------|
| 10R   | brown black black gold | brown black black brown (1%) |
| 22R   | red red black gold | red red black brown (1%) |
| 47R   | yellow violet black gold | yellow violet black brown (1%) |
| 100R  | brown black brown gold | brown black brown brown (1%) |
| 220R  | red red brown gold | red red brown brown (1%) |
| 330R  | orange orange brown gold | orange orange brown brown (1%) |
| 470R  | yellow violet brown gold | yellow violet brown brown (1%) |
| 1kR   | brown black red gold | brown black red brown (1%) |
| 2.2kR | red red red gold | red red red brown (1%) |
| 4.7kR | yellow violet red gold | yellow violet red brown (1%) |
| 10kR  | brown black orange gold | brown black orange brown (1%) |
| 22kR  | red red orange gold | red red orange brown (1%) |
| 47kR  | yellow violet orange gold | yellow violet orange brown (1%) |
| 100kR | brown black yellow gold | brown black yellow brown (1%) |
| 220kR | red red yellow gold | red red yellow brown (1%) |
| 470kR | yellow violet yellow gold | yellow violet yellow brown (1%) |
| 1MR   | brown black green gold | brown black green brown (1%) |

**5-band shortcuts.** A 5-band 1% resistor will have brown as its last
(tolerance) band and one extra digit color next to the multiplier. The
common trick:

- `brn-blk-blk-brn-brn` -> 1 0 0 x10 1% -> **1.00 kOhm**
- `brn-blk-blk-red-brn` -> 1 0 0 x100 1% -> **100 kOhm**
- `red-violet-blk-blk-brn` -> 2 7 0 x1 1% -> **270 Ohm**
- `yel-violet-blk-gld-brn` -> 4 7 0 x0.1 1% -> **47 Ohm** (gold = x0.1)

### 1d. Faded / unreadable bands — what to do

This is the #1 reality with old grab-bag resistors. Heat, UV, and flux
make brown look red, red look orange, violet look blue. Practical steps:

1. **Move the resistor around under a bright lamp.** Angle it so the light
   grazes the body. Bands are slightly raised (painted-on) and will catch a
   highlight; bare body won't.
2. **Use a 10x loupe or phone camera zoomed in.** Photograph and zoom.
3. **Try the multimeter as fallback** (see 1e) — this is the honest move
   when reading is ambiguous.
4. **If last band is gold or silver** -> 4-band. **If brown, red, green, or
   blue** -> 5-band. This single rule of thumb catches most reads.
5. **Watch for the "all the same color" trap.** Brown-red-orange-yellow
   sequences can blur into one band. If the first three "bands" look
   identical, you've got a single 4-band resistor with a high-multiplier
   body color, OR an unmarked component. Measure.
6. **Reject rule.** If you genuinely can't tell and the meter gives an
   open-loop reading, the part goes in a "?" cup — don't guess into a
   precision envelope-follower build.

### 1e. Multimeter fallback (resistance range)

1. Pull the resistor out of any circuit. **Always measure out-of-circuit.**
   In-circuit, parallel paths make the reading meaningless.
2. Set DMM to Ohms. **Auto-ranging meters:** just dial to Ohms. **Manual-ranging
   meters:** start at 200 Ohm for small values, work up — pick the lowest
   range that doesn't show "OL" (over-range).
3. Touch probes to the two leads. Read the value. **Don't touch both
   leads with your fingers** — your body is ~100 kOhm and will dump that in
   parallel with anything above ~10 kOhm. Touch only the leads, or use
   alligator-clip leads.
4. **For values > 1 MOhm:** expect the meter to take ~1 second to settle;
   some cheap meters under-read at the top of each range.
5. **For values < 10 Ohm:** use the lowest Ohm range; consider the
   meter-lead resistance (touch probes to each other — typical
   0.2–0.5 Ohm — and subtract from the reading).
6. **Sort the read into the matching cup.** Group by E24 decade.

> **Sanity check.** A 4-band resistor whose body is **light blue / pale
> blue** is usually a metal-film 1% part with a body color that *does not*
> encode value. Ignore body color; read the bands.

> **Output a tiny CSV-style inventory** as you go: e.g. write on the paper
> `4.7k x3, 10k x5, 100R x2` and stack each into its labelled cup. We can
> scan that into the BOM later.

---

## 2. Electrolytic capacitors (polarized, "can" style)

### 2a. Anatomy — what you're looking at

A cylindrical aluminum can with a plastic sleeve, two leads of
**different lengths**. The **longer lead is + (anode)**, the shorter is −
(cathode). On the body:

- A **vertical stripe with `-` chevrons** marks the **negative** side.
- The **top of the can** often has a **K-shaped or X-shaped score** — this
  is a safety vent, not a polarity marker.
- The **value** is printed like one of:

  ```
  10uF 25V
  100uF 16V
  470uF 35V
  ```

- Voltage rating follows the value, separated by a space. Always use a
  cap rated **at least** the rail voltage in your circuit.

### 2b. Polarity markers summary

| Indicator                       | Means            |
|---------------------------------|------------------|
| Longer lead                     | **+** positive   |
| Shorter lead                    | **−** negative   |
| Vertical stripe with `-` chevrons on can body | **−** side |
| Large `−` sign printed next to a lead | **−** side     |
| (No marking on can)             | Stripe side = −  |

> **Critical for the precision-rectifier charge cap.** Electrolytics
> installed backwards vent, fail short, and can pop. The longer-lead rule
> + stripe-side rule together give you a definitive answer even on
> old/scratched parts.

### 2c. 3-digit EIA shorthand (small electrolytics & some tantalum)

Some electrolytics and most tantalum caps print a 3-digit code instead of
the uF value. The system: `ABC` means **A.B x 10^C pF**.

Worked examples:

- `106` -> 10 x 10^6 pF = **10 uF**
- `107` -> 10 x 10^7 pF = **100 uF**
- `475` -> 47 x 10^5 pF = **4.7 uF**
- `226` -> 22 x 10^6 pF = **22 uF**
- `477` -> 47 x 10^7 pF = **470 uF**

A trailing letter is sometimes a voltage code (e.g. `A` = 10V, `C` = 16V,
`D` = 20V, `E` = 25V, `V` = 35V). When in doubt, the can itself will
have an explicit V rating.

### 2d. Confirming with a DMM that has capacitance mode

Many modern cheap DMMs (e.g. AstroAI, ANENG, Klein MM400, Fluke 101/107
excluded) include a `−|⊢` capacitance mode, usually 2 nF – 200 uF (sometimes
up to 20 mF). Procedure:

1. **Discharge the cap first.** Short the leads with a 1 kOhm resistor (not
   a screwdriver — large electrolytics can spark-weld). Important: a
   charged cap into a meter can blow the meter's fuse or its input clamp.
2. Pull the cap out of circuit (in-circuit, your body + parallel parts
   will lie to you, especially for ceramic caps).
3. Set DMM to `nF` or `uF`. Connect across the leads. (Polarity on
   electrolytic meter leads varies; if the meter shows only a positive
   value, polarity is reported.)
4. **Hand-electrolytic caps take a couple of seconds** for the reading
   to settle. The reading will climb up from a low value to the
   settled value; that's normal — it's the dielectric absorbing.
5. **Compare to printed value.** A new electrolytic usually reads 70–110%
   of marked value. **Below 60% or unstable -> it's tired; bin it for
   the envelope-follower timing RC (precision matters here).** Caps for
   bulk supply filtering can be a bit loose.

### 2e. If your meter has **no** capacitance mode

You can still do a basic "is it shorted?" check:

1. Set DMM to **Ohms**, lowest range.
2. Touch leads to cap (observing polarity; red+ to longer lead).
3. A good electrolytic initially reads **a low resistance that
   climbs up to OL (open-loop)** as it charges through the meter's test
   voltage. The bigger the cap, the longer it takes.
4. **A shorted cap reads near 0 Ohm and stays there.** Bin it.
5. **An open cap immediately reads OL.** Bin it.
6. This method cannot tell you the uF value — only "plausibly a cap, not
   dead." Use the printed value.

---

## 3. Ceramic capacitors (non-polarized, disc or "monolithic" MLCC)

### 3a. What they look like

- **Disc ceramics:** Tan/beige circular wafer, two leads, often
  marked with a **3-digit code** (e.g. `104`) and possibly a temperature
  coefficient code. Disc + axial leads sticking out the bottom = classic
  ceramic.
- **MLCC (monolithic):** Yellow, red, brown, or grey rectangular block,
  two leads on the bottom, often unmarked on tiny ones but larger
  ones show 3-digit codes.
- **No polarity.** Either lead can go anywhere.

### 3b. 3-digit EIA code

`ABC` means **A.B x 10^C pF**. The number you read *is* the value in pF.

Worked examples:

- `102` -> 10 x 10^2 pF = **1.0 nF** (= 1,000 pF)
- `103` -> 10 x 10^3 pF = **10 nF** (= 0.01 uF)
- `104` -> 10 x 10^4 pF = **100 nF** (= 0.1 uF)
- `223` -> 22 x 10^3 pF = **22 nF**
- `473` -> 47 x 10^3 pF = **47 nF**
- `474` -> 47 x 10^4 pF = **470 nF**
- `105` -> 10 x 10^5 pF = **1 uF**

### 3c. Reference chart (10 pF – 1 uF, common values)

| EIA code | Value        | Notes                              |
|----------|--------------|------------------------------------|
| 100      | 10 pF        | RF bypass / timing                 |
| 150      | 15 pF        |                                    |
| 220      | 22 pF        |                                    |
| 330      | 33 pF        |                                    |
| 470      | 47 pF        |                                    |
| 101      | 100 pF       | HF bypass                          |
| 221      | 220 pF       |                                    |
| 471      | 470 pF       |                                    |
| 102      | 1.0 nF       | Audio coupling, snubber            |
| 152      | 1.5 nF       |                                    |
| 222      | 2.2 nF       |                                    |
| 332      | 3.3 nF       |                                    |
| 472      | 4.7 nF       |                                    |
| 682      | 6.8 nF       |                                    |
| 103      | 10 nF        | HF decoupling                      |
| 153      | 15 nF        |                                    |
| 223      | 22 nF        |                                    |
| 333      | 33 nF        |                                    |
| 473      | 47 nF        |                                    |
| 683      | 68 nF        |                                    |
| 104      | 100 nF (0.1uF) | Universal decoupling; audio coupling |
| 224      | 220 nF       |                                    |
| 334      | 330 nF       |                                    |
| 474      | 470 nF       |                                    |
| 105      | 1.0 uF       | (50V rating or higher recommended) |

### 3d. Identifying unmarked ceramics

If the body is too small for a code to be printed:

1. **Largest capacitors in this family you can find** with bodies larger
   than 3 mm will be coded. Pick the smallest body in a single order of
   magnitude per decade to estimate.
2. **Use your DMM in capacitance mode** (out-of-circuit). That's the
   reliable fallback for ceramic MLCCs > 1 nF. **Capacitance meters are
   notoriously bad below 100 pF**, but anything >= 1 nF typically
   measures well.
3. **Voltage rating** is sometimes printed (e.g. `50V`, `Z5V`, `X7R`).
   The 3-letter code (`X7R`, `Y5V`, `Z5U`, `NPO`/`C0G`) is the dielectric
   class, not the value. **NPO/C0G** = stable, use for precision timing.
   **X7R** = +/-15%, fine for decoupling/filtering.
4. **Marked `104` or larger** codes are the most common grab-bag values.

---

## 4. Signal diodes (small glass / plastic axial-lead)

### 4a. Identifying by package marking

Through-hole signal diodes usually look like small black glass or
plastic cylinders with one **wide end (cathode, marked with a stripe)**
and one round end (anode).

| Marking on body         | Type             | Notes                            |
|-------------------------|------------------|----------------------------------|
| `1N4148`                | Silicon signal   | Fast switching, 100 mA, 75V      |
| `1N914` (or `1N914B`)   | Silicon signal   | Older, equivalent to 1N4148      |
| `1N5817`                | **Schottky**     | 1A, 20V, low Vf                   |
| `1N5819`                | Schottky         | 1A, 40V (twin of 1N5817)         |
| `1N4001`–`1N4007`       | Rectifier        | Big black epoxy, **not signal**  |
| `BAT41`, `BAT46`        | Schottky signal  | Small glass, similar to 1N5817   |

**Visual distinguishers:**

- **Schottky (1N5817)** is usually **larger black epoxy** with one
  stripe; often rated >= 1 A.
- **1N4148 / 1N914** is a **small glass body** (DO-35), ~3 mm long.
- **1N400x rectifier** is a **big black plastic** cylinder with the
  full number on the body.

For the precision-rectifier circuit, only **1N4148** or an equivalent
small-signal switching diode will do (low leakage, fast recovery).
1N5817 is also usable but its lower Vf shifts the rectifier's forward
drop behavior.

### 4b. Diode-test mode — the definitive check

Set DMM to the **diode mode** (the symbol with the triangle and bar).
This drives a small current (~1–5 mA) through the junction and reads the
forward voltage.

**Procedure:**

1. Pull the diode out of circuit (in-circuit the parallel paths lie).
2. Connect the **red probe to the anode (non-stripe) end**, **black probe
   to the cathode (stripe) end** — forward bias.
3. Read the **forward voltage (Vf)**:

   | Reading                          | Type                                      |
   |----------------------------------|-------------------------------------------|
   | **0.55–0.75 V**                  | Silicon signal diode (1N4148, 1N914, 1N400x) |
   | **0.20–0.40 V**                  | **Schottky** (1N5817, BAT41)              |
   | **1.5–2.5 V**                    | **LED** (not a signal diode; doesn't belong here) |
   | **0.00 V**                       | **Shorted** — bin                         |
   | **OL / no reading** both ways    | **Open** — bin                            |

4. **Reverse the probes.** A good diode should read **OL** in reverse
   bias (no conduction). If it conducts both ways -> shorted -> bin.

**Side-by-side test (recommended):** lay all candidate diodes on the
table, stripe-end aligned to your right. Flip DMM to diode mode, red
on left, black on right. Slide through them. They should all read
~0.6–0.7 V (silicon) or ~0.3 V (Schottky). Mixed reads point to a
non-diode in the batch (LED, Zener, BJT).

---

## 5. Op-amps (LM358 / LM324 / TL072)

### 5a. Identifying by package + top marking

Through-hole op-amps come in **DIP (Dual In-line Package)** — the
rectangular black plastic with two rows of pins.

**Read the top marking.** Common top-line codes:

| Top marking   | Part          | Channels | Package |
|---------------|---------------|----------|---------|
| `LM358P` / `LM358N` / `LM358` | LM358 | **Dual** (2 op-amps in 1 chip) | **DIP-8** (8 pins) |
| `LM324P` / `LM324N` / `LM324` | LM324 | **Quad** (4 op-amps in 1 chip) | **DIP-14** (14 pins) |
| `TL072P` / `TL072CP` / `TL072` | TL072 | **Dual**, JFET input, low noise | **DIP-8** |
| `TL074` / `TL074CN`            | TL074 | **Quad**, JFET input, low noise | **DIP-14** |
| `LM741CN` / `uA741`            | 741   | Single, classic | **DIP-8** |

**Pin-count rule:** count the pins on the bottom edge.

- **DIP-8** -> 4 pins per side, 8 total -> one op-amp **dual** (LM358, TL072) or classic single (LM741)
- **DIP-14** -> 7 pins per side, 14 total -> **quad** (LM324, TL074)

**Letters after the part number** (P, N, CP, CN) are the package /
temperature grade. They don't change the function for your purposes —
any of them will work in the circuit.

### 5b. Spotting ICs in a grab-bag

- ICs feel heavier than resistors and **look like a flat rectangular
  block**, not a cylinder.
- Two parallel rows of pins, **0.1" (2.54 mm) pitch**.
- Top marking is **laser-etched** text — sometimes very fine; use the
  10x loupe.
- **No polarity indicator on the body, but pin 1 is marked** by a small
  dot, a notch on one end, or an indented circle on the top face. Pin 1
  is the **lower-left pin when the notch faces UP and away from you**
  (standard convention).
- **Skip anything you can't read.** Unmarked or unrecognizable chips
  go in the "?" cup.

### 5c. Quick DMM sanity check on an op-amp

You don't need to fully characterize it; just confirm it isn't
short-circuited.

1. Out of circuit.
2. Set DMM to Ohms (any range).
3. Touch the probes to **any two pins of the same chip**. A healthy
   op-amp should NOT read near 0 Ohm (~= short) between most pin pairs;
   a few internal ESD diode pairs will read ~0.6–0.7 V in diode mode.
4. Look for **pin-to-pin shorts on the supply rails** (pins 8 and 4 on
   LM358 / TL072 / LM741; pins 4 and 11 on LM324 / TL074) — those
   should never read ~0 Ohm. If they do, it's dead.

You can't actually *test* the analog function without a circuit board or
test fixture. Don't stress over this — if it reads as "not obviously
shorted," trust it for the build, and verify on the bench after
assembly.

### 5d. Preferred picks for the precision rectifier / envelope follower

From your grab-bag, the ranking by suitability:

1. **TL072** — low noise JFET input, excellent for the precision
   rectifier where diode drop and bias currents matter. Best choice.
2. **LM358** — also fine, widely available. Slightly higher input bias
   current than TL072; offset is fine for our audio envelope-follower use.
3. **LM324** — quad version of LM358. One chip gives you 4 op-amps; only
   useful if your schematic needs >= 3 stages.
4. **LM741** — fine but noisier and slower than the others; avoid if you
   have a choice.

If you find multiple TL072s, they are gold for the precision rectifier
input stage. Pair with an LM358 for the envelope follower if needed.

---

## 6. Suggested workflow (the "do this in order" plan)

Aimed at finishing the sort in a single ~1-hour session on a desk.

1. **Empty the bag onto a flat sheet.** Sweep with your hand to spread.
   Visually split into four piles based on shape:
   - **Tiny tan discs / small yellow-red rectangles** -> ceramic caps
   - **Cans with plastic sleeves** -> electrolytics
   - **Little cylinders, axial leads, painted bands** -> resistors
   - **Black glass / black plastic with stripe** -> diodes
   - **Flat black rectangles with two rows of pins** -> ICs (set aside)
2. **Sort the electrolytics first.** Read the uF and V values printed on
   each can. Place each into labelled rows (1uF, 10uF, 100uF, 470uF...).
   Note polarity (longer lead = +).
3. **Sort ceramics by code.** If the code is readable, pull the value
   from the table above and stack by value. Unmarked small ones: set
   aside for a capacitance-meter pass.
4. **Sort diodes.** Match body marking to the table. Then run the diode
   test on **every diode in one polarity**, red probe to the
   non-stripe end. Anything reading 0.6–0.7 V is silicon; 0.2–0.4 V is
   Schottky. Place each into its labelled pile. Verify reverse reads OL.
5. **Sort resistors.** Go through **slowly**, one at a time. Read
   the bands. For each resistor:
   - If confident: place in the value cup.
   - If faded: photograph under bright grazing light. Still ambiguous
     after that -> use the meter.
   - **In all cases, for the small handful near your BOM values (4.7k,
     10k, 22k, 47k, 100k, 220k, 1M, etc.), confirm with the meter.**
     This is non-negotiable — getting a "10k" wrong when the schematic
     needs 47k will cost you an afternoon of debugging.
6. **Identify any ICs.** Read the top marking; count the pins; look up
   in the table above. Set the matched parts aside in anti-static foam
   (or aluminum foil).
7. **Cap-mode pass for unmarked ceramics.** One cap at a time on the
   meter. Match reading to nearest E24 cap value.

### Output to me

When sorted, give me a list like:

```
Resistors:        100R x2, 1k x5, 4.7k x3, 10k x8, 22k x2, 47k x4, 100k x3, 220k x1, 1M x2, 10M x0
E-caps:           1uF/50V x1, 10uF/25V x3, 100uF/16V x2, 470uF/25V x2
C-caps:           100nF x6, 10nF x2, 1nF x1, 100pF x3
Diodes:           1N4148 x4, 1N5817 x1
ICs:              TL072 x1, LM358 x2
Faded / unknown:  3 resistors (boxes, no readable bands), 2 ceramics (no marking, DMM read 0.97uF and "OL")
```

With that I can finalize the precision-rectifier / envelope-follower BOM
and tell you which values we're short on.
